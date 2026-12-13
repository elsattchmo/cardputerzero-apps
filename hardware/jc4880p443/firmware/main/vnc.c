/* The VNC viewer: cydproto's VNC_* (CAPS vnc). VNC_START hands the source to the cast task, which dials it and draws
 * its own message screen; while a cast is busy (CONNECTING or ON) the board owns the screen and touch (cyd.c holds its
 * drawing). The last source (host, port and, only with CYD_VNC_SAVE, its password) is kept in NVS "cydvnc". Every end
 * (failed or stopped) closes the socket, wipes the password from RAM, gives the screen back and sends the state.
 * The session is RFB 3.8 (None or VNC authentication) into a remote framebuffer in PSRAM (vnc_fb, RGB565); the flush
 * (cyd.c) has the PPA scale its changed 16-pixel blocks onto the whole screen, letterboxed (vnc_take). Raw and
 * CopyRect are decoded here, Tight and ZRLE in vncdec.c.
 * Updates: with RFB's ContinuousUpdates (and Fence, which TigerVNC needs for it) the server streams them; otherwise PIPE
 * incremental requests stay in flight, the next sent at each update's header (before its decode), at most 60 a second.
 * While a cast is connecting or ON the board's Wi-Fi power save is off (wifi_cyd_fast); ON logs a stats line every
 * VNC_STATS_S.
 * Touch is the mouse and VNC_KEY the keyboard: both only queue their RFB messages (inq), which the task sends between
 * its reads, so a server that stops reading never blocks cyd's mtx or the USB rx path. A loss while ON reconnects with a
 * backoff for VNC_RETRY_S.
 * Accept casts (VNC_LISTEN): while it is on, the board awake and its Wi-Fi up, a small listener task (its own short
 * internal stack, only then) accepts one connection at a time on TCP 5500 and hands it to a cast task; the same session
 * runs on it (no reconnect: it can't be dialled back). After the ServerInit a device not allowed yet waits for the approve
 * prompt (ASKING: only the prompt's buttons take touch, nothing goes to the server, it isn't read); "always" remembers
 * its address and desktop name in NVS "cydvnc" (allowed, up to 8). */
#include "vnc.h"
#include "cyd.h"
#include "cydproto.h"
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "lwip/netdb.h"
#include "lwip/sockets.h"
#include "mbedtls/des.h"
#include "nvs.h"

#ifndef VNC_RETRY_S
#define VNC_RETRY_S 60          /* reconnecting after a loss gives up after this long (Task 3; p4sim builds with 3) */
#endif
#define CONNECT_MS 5000
#define HANDSHAKE_S 10
#define STACK 8192              /* the cast task's, internal */
#define DMA_HEADROOM 16384      /* internal DMA-capable RAM a cast never starts below (esp_hosted's SDIO, the PPA) */
#define REQ_MS 17               /* update requests: at most 60 a second */
#define PIPE 2                  /* without ContinuousUpdates: incremental requests kept in flight */
#define CU_MAX 8                /* EnableContinuousUpdates sent at most this often a connection (a server that keeps ending
                                 * them gets requests) */
#ifndef VNC_STATS_S
#define VNC_STATS_S 10          /* ON: the stats line this often (p4sim builds with 1) */
#endif
#define MAX_K (255 * 16)        /* the PPA scales below 256 */
#define FONT_HEIGHT 29          /* font.h's FONT_H */
#define TAP_MS 500              /* a finger up sooner, unmoved: a left click; later: a right click */
#define MOVE_PX 10              /* moved further: a left drag */
#define CORNER_PX 80            /* a press starting in the top-left corner this big ... */
#define CORNER_MS 2000          /* ... held this long without moving stops the cast */
#define SCROLL_PX 20            /* two fingers: a wheel step per this much of their mean's movement */
#define POINTER_MS 30           /* a drag's moves at most this often */
#define POLL_MS 10              /* ON: recv wakes this often to send queued input */
#define INQ 32                  /* queued input messages (8 bytes each); when full, pointer events coalesce */
#define KEYS 8                  /* keys held down that a stop releases */
#define STOP_FLUSH_MS 300       /* a stop with buttons or keys held waits this long for their releases to be sent */
#ifndef VNC_LISTEN_PORT
#define VNC_LISTEN_PORT CYD_VNC_LISTEN_PORT   /* p4sim builds with 0: any free port (stdin "lport") */
#endif
#ifndef VNC_FIRST_S
#define VNC_FIRST_S 10          /* an incoming connection: from its accept, one deadline for its version (peeked by the
                                 * listener: only "RFB 0..." becomes a cast) and its handshake up to the ServerInit */
#endif
#ifndef VNC_GAP_MS
#define VNC_GAP_MS 2000         /* at least this long between the listener's accepts */
#endif
#ifndef VNC_COOL_S
#define VNC_COOL_S 10           /* an address whose connection failed or was denied is closed at once this long */
#endif
#ifndef VNC_ASK_S
#define VNC_ASK_S 20            /* the approve prompt waits this long, then denies */
#endif
#ifndef VNC_PASS_S
#define VNC_PASS_S 60           /* the prompt asking for an incoming cast's password waits this long, then denies */
#endif
#define APW 31                  /* a saved incoming password: its address (16 with the NUL), the password (9), the MAC
                                 * it was saved from (6) */
#define LSTACK 2560             /* the listener's, internal: sockets only (no log, no state send, no task creation; the
                                 * cast task and vnc_tick do those); its unused part is logged when it goes */
#define ALLOWED 8               /* devices allowed always */
#define ENT 80                  /* "address|desktop name": 15 + 1 + 63, NUL */
#define C_FG 0xE73C
#define C_DIM 0x8C51
#define C_BTN 0x31A6            /* cyd.c's key colours */
#define C_ACC 0x055D

static const char *TAG = "vnc";
static SemaphoreHandle_t vmtx;
static SemaphoreHandle_t txm;   /* the socket's sends and its close (all on the cast task) */
static TaskHandle_t tsk;   /* the cast task, one per cast (its 8 KB internal stack only while casting); under vmtx */
/* under vmtx: the state as VNC_STATE carries it, and the last source */
static volatile int st = CYD_VNC_IDLE;
static int why, sock = -1, shutting;   /* shutting: vnc_stop is shutting sock down (outside vmtx): its fd stays open */
static volatile int stop_req;   /* VNC_STOP (or SLEEP): the task ends the cast with stop_why */
static int stop_why;
static char host[64], name[64], reason[81];
static int fwhy;                /* the task's failure, set by vnc_fail and made the state by end_cast; and its reason */
static char freason[81];
static uint16_t port;
static int saved;               /* a password is saved in NVS for host:port */
/* an incoming cast (Accept casts), under vmtx: the peer's address and desktop name, what the prompt was answered (-1 not
 * yet; 0 deny, 1 this time, 2 always) and the button a press on it started on */
static int incoming, ask_btn = -1;
static volatile int ask_ans = -1;
static char paddr[16], pname[64];
/* the prompt asking for its VNC password (under vmtx): asking for one, the user's Save (kept with "always"), the prompt
 * to draw again (a key, the toggle). Typed into pass. The task's: what that prompt answered (its approval), and whether
 * pass came from NVS */
static int ask_pw, ask_save;
static volatile int ask_redraw;
static int pw_ans, pw_old;
static uint8_t *apw_buf;        /* NVS "apw" (ALLOWED x APW, PSRAM), under vmtx; wiped after each use */
/* the incoming peer as take() found it (under vmtx): its MAC (lwIP's ARP entry for its address), or relayed (its address
 * is the board's gateway, e.g. cp0's hotspot 10.77.0.1, or it has no ARP entry): its password is then never saved or used */
static uint8_t pmac[6];
static int prelay;
static uint32_t gen;            /* under vmtx: each cast's number (vnc_shown_gen) */
/* the listener: VNC_LISTEN's switch, its task (only while listening), told to go, the port it listens on; under vmtx.
 * pend: a connection whose version was peeked, for vnc_tick to make a cast (pend_at: its accept, ms); cool: the address
 * that last failed or was denied, until then; lerr: the last bind error (0 none); lhw: its stack never used; lref: an
 * address refused (and why: 1 a cast is on, 2 cooling down, 3 not VNC or too slow), for vnc_tick to log */
static int listen_want, lport, pend = -1, lerr, lhw = -1, lref_why;
static uint32_t pend_ip, pip, cool_ip, lref_ip;
static int64_t pend_at, cool_until, pre_dl;   /* pre_dl: the incoming cast's deadline before its ServerInit (task) */
static TaskHandle_t ltsk;
static volatile int lstop;
static char (*alw)[ENT];        /* the devices allowed always, oldest first (PSRAM; NVS "allowed": VNC_ALLOWED_R's form) */
static int nalw;
static uint8_t *alw_blob;       /* NVS's copy and VNC_ALLOWED_R's payload (PSRAM) */
/* the remote framebuffer (vnc.h): written by the task; swapped and freed under the fb lock, then vmtx (the flush reads
 * it under the fb lock). The geometry: the desktop scaled by k/16 to ow x oh at ox, oy on the screen; and the union of
 * what changed since the last take; under vmtx */
uint16_t *vnc_fb;
int vnc_fw, vnc_fh;
static int gk = 16, gox, goy, d_on, d_x0, d_y0, d_x1, d_y1;
/* the request, for the task (under vmtx) */
static char pass[9];
static int pass_len, req_same, req_save;
int vnc_jpeg_off;               /* the task: 1 a JPEG was refused this cast, 2 and SetEncodings went without JPEG */
/* under vmtx: input for the task to send (8-byte slots: PointerEvent 6 bytes, KeyEvent 8), and the fingers (screen
 * coordinates): finger 0's down point and time, and what its press has become */
static uint8_t inq[INQ][8];
static int inq_r, inq_n;
#define Q(i) inq[(inq_r + (i)) % INQ]
static uint8_t lastp[8];        /* the last PointerEvent queued: its mask is what the server holds down */
static uint32_t keys[KEYS];     /* keysyms the server holds down */
static int nkeys;
static int64_t stop_ms;         /* a stop's releases are being sent: the socket is shut down at this time if still open */
static struct { int down, x, y; } fg[2];
static int x0, y0, moved, cancel, dragging, corner, sx, sy;   /* sx, sy: two fingers' mean at the last wheel step */
static int64_t t_down, t_ptr;
/* the task's: requests in flight; ContinuousUpdates (0 off, 1 on, 2 being turned off for a DesktopSize: on again at its
 * EndOfContinuousUpdates) and how often enabled; the stats since the last line (us; net: in recv, dec: decoding) */
static int outq, cu, cu_n;
static struct { int64_t t0, net, dec; uint32_t upd, rects, bytes; } cs;
unsigned vnc_rects[VNC_RK_N];
uint32_t vnc_blit_us;

static void input_reset(void)   /* under vmtx: no input queued, nothing held, no finger */
{
    inq_n = 0; nkeys = 0; stop_ms = 0;
    memset(lastp, 0, sizeof lastp); memset(fg, 0, sizeof fg);
    x0 = y0 = moved = cancel = dragging = corner = 0;
}

static void vnc_task(void *arg);

static void heap_log(const char *what)
{
    ESP_LOGI(TAG, "%s: internal %u free (largest %u), DMA %u (largest %u), PSRAM %u", what,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL), (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_DMA), (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_DMA),
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM));
}

/* room for a task's internal stack: a free internal block that big (its TCB beside it), and the C6's SDIO, the PPA and
 * the SD card still DMA_HEADROOM of internal DMA-capable RAM after it */
static int room(int stack)
{
    return heap_caps_get_largest_free_block(MALLOC_CAP_INTERNAL) >= (size_t)stack + 512 &&
           heap_caps_get_free_size(MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA) >= (size_t)stack + DMA_HEADROOM;
}

int vnc_busy(void) { return st == CYD_VNC_CONNECTING || st == CYD_VNC_ON || st == CYD_VNC_ASKING; }

uint32_t vnc_shown_gen(void)
{
    xSemaphoreTake(vmtx, portMAX_DELAY);
    uint32_t g = st == CYD_VNC_ASKING || st == CYD_VNC_ON ? gen : 0;
    xSemaphoreGive(vmtx);
    return g;
}

/* the task: the cast's failure, with that why and reason (a stop, or the first, wins); -1. The state stays busy until
 * end_cast makes it FAILED with the screen given back (or a reconnect clears it), so no host picture lands on the cast */
int vnc_fail(int w, const char *fmt, ...)
{
    char r[sizeof reason];
    va_list ap; va_start(ap, fmt); vsnprintf(r, sizeof r, fmt, ap); va_end(ap);
    for (char *c = r; *c; c++) if (*c < 0x20 || *c > 0x7E) *c = '?';
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int set = !stop_req && !fwhy;
    if (set) { fwhy = w; memcpy(freason, r, sizeof freason); }
    xSemaphoreGive(vmtx);
    if (set) ESP_LOGW(TAG, "cast error (%d): %s", w, r);
    return -1;
}

uint16_t vnc_state(uint8_t *a)
{
    uint16_t n = 0;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    a[n++] = (uint8_t)st; a[n++] = (uint8_t)why;
    uint16_t v[3] = { (uint16_t)vnc_fw, (uint16_t)vnc_fh, incoming ? 0 : port };
    for (int i = 0; i < 3; i++) { a[n++] = v[i] & 0xFF; a[n++] = v[i] >> 8; }
    a[n++] = (uint8_t)((incoming ? CYD_VNC_INCOMING : saved ? 1 : 0) | (lport ? CYD_VNC_LISTENING : 0) |
                       (st == CYD_VNC_ASKING && ask_pw ? CYD_VNC_NEEDPASS : 0));
    const char *s[3] = { incoming ? paddr : host, incoming ? pname : name, reason };
    for (int i = 0; i < 3; i++) { size_t k = strlen(s[i]); a[n++] = (uint8_t)k; memcpy(a + n, s[i], k); n += k; }
    xSemaphoreGive(vmtx);
    return n;
}

uint16_t vnc_result_pack(uint8_t *a, const uint8_t ip[4], uint16_t pt, const char *nm, const char *hn)
{
    uint16_t n = 0;
    memcpy(a, ip, 4); n = 4;
    a[n++] = pt & 0xFF; a[n++] = pt >> 8;
    size_t k = nm ? strnlen(nm, 63) : 0;
    a[n++] = (uint8_t)k; if (k) memcpy(a + n, nm, k); n += k;
    k = hn ? strlen(hn) : 0;
    if (k >= 6 && !strcasecmp(hn + k - 6, ".local")) k -= 6;
    if (k > 63) k = 63;
    a[n++] = (uint8_t)k; if (k) memcpy(a + n, hn, k); n += k;
    return n;
}

int vnc_start(const uint8_t *p, uint16_t len)
{
    /* u8 host_len, host, u16 port, u8 pass_len, pass, u8 flags */
    if (len < 1 || p[0] > 63 || len < 1 + p[0] + 3) return CYD_E_LENGTH;
    int hl = p[0], pl = p[1 + hl + 2];
    if (pl > 8 || len != 1 + hl + 3 + pl + 1) return CYD_E_LENGTH;
    uint16_t po = cyd_u16(p + 1 + hl);
    for (int i = 0; i < hl; i++) {
        uint8_t c = p[1 + i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '.' || c == '-')) return CYD_E_RANGE;
    }
    if (hl && !po) return CYD_E_RANGE;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int e = tsk || vnc_busy() || (!hl && !host[0]) ? CYD_E_RANGE : 0;   /* tsk: the last cast's task still exiting */
    if (!e) {
        incoming = 0; gen++;
        req_same = !hl || ((int)strlen(host) == hl && !memcmp(host, p + 1, hl) && port == po);
        if (!req_same) { memcpy(host, p + 1, hl); host[hl] = 0; port = po; name[0] = 0; }
        req_save = p[len - 1] & CYD_VNC_SAVE;
        memcpy(pass, p + 1 + hl + 3, pl); pass[pl] = 0; pass_len = pl;
        saved = pl ? req_save : req_same && saved;
        st = CYD_VNC_CONNECTING; why = CYD_VNC_W_NONE; reason[0] = 0; stop_req = 0; fwhy = 0; vnc_fw = vnc_fh = 0;
        input_reset();   /* a finger left down by the last cast is no press of this one */
        /* internal stack: the task writes NVS (no PSRAM stack while the cache is off). It never takes the last of the
         * internal DMA-capable RAM: the C6's SDIO transfers need it */
        if (!room(STACK) || xTaskCreate(vnc_task, "vnc", STACK, NULL, 5, &tsk) != pdPASS) {
            tsk = NULL;
            memset(pass, 0, sizeof pass); pass_len = 0;
            st = CYD_VNC_FAILED; why = CYD_VNC_W_SIZE;
            snprintf(reason, sizeof reason, "Not enough memory to start a cast");
            ESP_LOGW(TAG, "%s", reason);
            heap_log("cast refused");
        }
    }
    xSemaphoreGive(vmtx);
    return e;
}

static void drop_slot(int k)   /* under vmtx: queued message k removed */
{
    for (int i = k; i + 1 < inq_n; i++) memcpy(Q(i), Q(i + 1), 8);
    inq_n--;
}

static int coalesce(void)   /* under vmtx: drops one PointerEvent the next one supersedes (a move first); 0 if none */
{
    int k = -1;
    for (int i = 0; i + 1 < inq_n; i++) {
        if (Q(i)[0] != 5 || Q(i + 1)[0] != 5) continue;
        if (Q(i)[1] == Q(i + 1)[1]) { k = i; break; }   /* a move: nothing but a position lost */
        if (k < 0) k = i;
    }
    if (k < 0) return 0;
    drop_slot(k);
    return 1;
}

static int drop_press(const uint8_t m[8])   /* under vmtx: drops a queued key press (m's own key first) for the release m;
                                             * 0 if none: releases win over presses */
{
    int k = -1;
    for (int i = 0; i < inq_n; i++) {
        if (Q(i)[0] != 4 || !Q(i)[1]) continue;
        if (m[0] == 4 && !memcmp(Q(i) + 4, m + 4, 4)) { k = i; break; }
        if (k < 0) k = i;
    }
    if (k < 0) return 0;
    drop_slot(k);
    return 1;
}

static int input_put(const uint8_t m[8])   /* under vmtx: for the task to send; 0 if it can't be queued */
{
    if (inq_n == INQ && m[0] == 5 && Q(INQ - 1)[0] == 5) { memcpy(Q(INQ - 1), m, 8); return 1; }   /* absolute state */
    if (inq_n == INQ && !coalesce() && !(!m[1] && drop_press(m))) return 0;   /* m[1] 0: a button or key release */
    memcpy(Q(inq_n++), m, 8);
    return 1;
}

static int key_put(uint32_t k, int down)   /* under vmtx: a KeyEvent, and which keys are held; 0 if it can't be queued */
{
    if (!input_put((const uint8_t[8]){ 4, (uint8_t)down, 0, 0, (uint8_t)(k >> 24), (uint8_t)(k >> 16), (uint8_t)(k >> 8), (uint8_t)k }))
        return 0;
    int i = 0;
    while (i < nkeys && keys[i] != k) i++;
    if (down && i == nkeys && nkeys < KEYS) keys[nkeys++] = k;
    if (!down && i < nkeys) keys[i] = keys[--nkeys];
    return 1;
}

static int release_all(void)   /* under vmtx, ON: the releases of every button and key held queued; 1 if any */
{
    int any = lastp[1] || nkeys;
    if (lastp[1]) { uint8_t m[8]; memcpy(m, lastp, 8); m[1] = 0; input_put(m); }
    for (int i = nkeys; i-- > 0;) key_put(keys[i], 0);   /* each from the end; one that can't be queued is let go */
    nkeys = 0;
    return any;
}

static void stop_cast(int w)   /* the task ends the cast: IDLE with that why */
{
    int s = -1;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (vnc_busy() && !stop_req) {
        stop_req = 1; stop_why = w;
        /* held buttons or keys: the task sends their releases, then closes; vnc_tick shuts down after STOP_FLUSH_MS */
        if (st == CYD_VNC_ON && release_all()) stop_ms = esp_timer_get_time() / 1000 + STOP_FLUSH_MS;
        else if ((s = sock) >= 0) shutting++;   /* the task keeps the fd open until the shutdown is done (drop_sock) */
    }
    xSemaphoreGive(vmtx);
    if (s < 0) return;
    shutdown(s, SHUT_RDWR);   /* a blocked recv returns; outside vmtx: lwIP waits for its own task */
    xSemaphoreTake(vmtx, portMAX_DELAY);
    shutting--;
    xSemaphoreGive(vmtx);
}

void vnc_stop(void) { stop_cast(CYD_VNC_W_STOPPED); }

static void ask_key(uint32_t k)   /* under vmtx, the password prompt: a key pressed on cp0's keyboard */
{
    if (k >= 0x20 && k <= 0x7E && pass_len < 8) { pass[pass_len++] = (char)k; pass[pass_len] = 0; }
    else if (k == 0xFF08 && pass_len) pass[--pass_len] = 0;
    else if ((k == 0xFF0D || k == 0xFF8D) && pass_len) ask_ans = 1;   /* Enter: allowed this time (not with no password) */
    else if (k == 0xFF1B) ask_ans = 0;
    ask_redraw = 1;
}

int vnc_key(const uint8_t *p, uint16_t len)   /* u32 keysym, u8 down: a KeyEvent; or a key for the password prompt */
{
    if (len != 5) return CYD_E_LENGTH;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (st == CYD_VNC_ASKING && ask_pw && !stop_req && ask_ans < 0) {
        if (p[4]) ask_key((uint32_t)p[3] << 24 | (uint32_t)p[2] << 16 | p[1] << 8 | p[0]);
        xSemaphoreGive(vmtx);
        return 0;
    }
    int e = st != CYD_VNC_ON || stop_req || !key_put((uint32_t)p[3] << 24 | (uint32_t)p[2] << 16 | p[1] << 8 | p[0], p[4] ? 1 : 0)
            ? CYD_E_RANGE : 0;
    xSemaphoreGive(vmtx);
    return e;
}

/* ---- Accept casts ---- */
static uint8_t *alw_reply;      /* VNC_ALLOWED_R's payload (PSRAM; only its handler writes it, under cyd's mtx) */

static uint16_t allowed_pack(uint8_t *a)   /* under vmtx: VNC_ALLOWED_R's form of alw (also NVS's) */
{
    uint16_t n = 1;
    a[0] = (uint8_t)nalw;
    for (int i = 0; i < nalw; i++) { size_t k = strlen(alw[i]); a[n++] = (uint8_t)k; memcpy(a + n, alw[i], k); n += k; }
    return n;
}

static void allowed_save(void)   /* under vmtx: NVS "allowed" (from the cast task or a handler: internal stacks) */
{
    uint16_t n = allowed_pack(alw_blob);
    nvs_handle_t nh;
    if (nvs_open("cydvnc", NVS_READWRITE, &nh) != ESP_OK) return;
    nvs_set_blob(nh, "allowed", alw_blob, n);
    nvs_commit(nh);
    nvs_close(nh);
}

/* under vmtx: the incoming casts' saved passwords (NVS "apw": ALLOWED x APW, address, password, MAC, oldest first; 1.2.2's
 * "apass" had no MAC and is dropped at boot) */
static int apw_load(nvs_handle_t nh)   /* into apw_buf: how many */
{
    size_t n = ALLOWED * APW;
    return apw_buf && nvs_get_blob(nh, "apw", apw_buf, &n) == ESP_OK ? (int)(n / APW) : 0;
}

static int apw_get(const char *addr, const uint8_t mac[6], char *pw)   /* 1 and pw (9 bytes) when one is saved for addr
                                                                        * from that MAC */
{
    nvs_handle_t nh;
    int k = 0, found = 0;
    if (nvs_open("cydvnc", NVS_READONLY, &nh) == ESP_OK) { k = apw_load(nh); nvs_close(nh); }
    for (int i = 0; i < k && !found; i++)
        if (!strncmp((char *)apw_buf + i * APW, addr, 16) && !memcmp(apw_buf + i * APW + 25, mac, 6)) {
            memcpy(pw, apw_buf + i * APW + 16, 9); pw[8] = 0; found = 1;
        }
    if (apw_buf) memset(apw_buf, 0, ALLOWED * APW);
    return found;
}

static void apw_put(const char *addr, const char *pw, const uint8_t *mac)   /* pw saved for addr from mac (the oldest
                                                                            * dropped when full); pw NULL: addr's
                                                                            * forgotten; addr NULL too: all */
{
    nvs_handle_t nh;
    if (!apw_buf || nvs_open("cydvnc", NVS_READWRITE, &nh) != ESP_OK) return;
    int k = addr ? apw_load(nh) : 0, j = 0;
    for (int i = 0; i < k; i++)
        if (strncmp((char *)apw_buf + i * APW, addr, 16)) memmove(apw_buf + j++ * APW, apw_buf + i * APW, APW);
    if (pw) {
        if (j == ALLOWED) { memmove(apw_buf, apw_buf + APW, (ALLOWED - 1) * APW); j--; }
        memset(apw_buf + j * APW, 0, APW);
        strncpy((char *)apw_buf + j * APW, addr, 15);
        strncpy((char *)apw_buf + j * APW + 16, pw, 8);
        memcpy(apw_buf + j * APW + 25, mac, 6);
        j++;
    }
    if (j) nvs_set_blob(nh, "apw", apw_buf, (size_t)j * APW);
    else nvs_erase_key(nh, "apw");
    nvs_commit(nh);
    nvs_close(nh);
    memset(apw_buf, 0, ALLOWED * APW);
}

static void apw_forget(const char *ent)   /* under vmtx: the password saved for an allowed device's address ("addr|name") */
{
    char a[16];
    snprintf(a, sizeof a, "%.*s", (int)strcspn(ent, "|"), ent);
    apw_put(a, NULL, NULL);
}

static int allowed_find(const char *e)   /* under vmtx: its index, or -1 */
{
    for (int i = 0; alw && i < nalw; i++) if (!strcmp(alw[i], e)) return i;
    return -1;
}

static int allowed_addr(const char *a)   /* under vmtx: a device at address a is allowed always (any desktop name) */
{
    size_t k = strlen(a);
    for (int i = 0; alw && i < nalw; i++) if (!strncmp(alw[i], a, k) && alw[i][k] == '|') return 1;
    return 0;
}

static void allowed_add(const char *e)   /* under vmtx: last in the list (the oldest dropped when full), saved */
{
    if (!alw || allowed_find(e) >= 0) return;
    if (nalw == ALLOWED) { apw_forget(alw[0]); memmove(alw[0], alw[1], (ALLOWED - 1) * ENT); nalw--; }
    snprintf(alw[nalw++], ENT, "%s", e);
    allowed_save();
}

void vnc_listen(int on)
{
    xSemaphoreTake(vmtx, portMAX_DELAY);
    listen_want = on;   /* vnc_tick starts the listener or tells it to go (and closes a connection it handed over) */
    if (!on && st == CYD_VNC_ASKING && ask_ans < 0) ask_ans = 0;   /* off: a cast asking is denied */
    xSemaphoreGive(vmtx);
}

int vnc_approve(const uint8_t *p, uint16_t len)   /* u8 0 deny, 1 this time, 2 always [, u8 flags, u8 pass_len, pass] */
{
    if (len != 1 && (len < 3 || p[2] > 8 || len != 3 + p[2])) return CYD_E_LENGTH;
    for (int i = 3; i < len; i++) if (p[i] < 0x20 || p[i] > 0x7E) return CYD_E_RANGE;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int e = p[0] > 2 || st != CYD_VNC_ASKING || stop_req || ask_ans >= 0 ? CYD_E_RANGE : 0;
    if (!e && ask_pw && p[0] && !(len > 1 && p[2]) && !pass_len) e = CYD_E_RANGE;   /* allowed with no password: no */
    if (!e && len > 1 && ask_pw) {   /* the password sent replaces what was typed; its Save is the answer's */
        if (p[2]) { memset(pass, 0, sizeof pass); memcpy(pass, p + 3, p[2]); pass_len = p[2]; }
        ask_save = p[1] & CYD_VNC_SAVE;
    }
    if (!e) ask_ans = p[0];
    xSemaphoreGive(vmtx);
    return e;
}

int vnc_allowed(const uint8_t *p, uint16_t len, const uint8_t **out)   /* u8 op [, u8 index]: n, or -CYD_E_* */
{
    if (!len) return -CYD_E_LENGTH;
    if (p[0] > 2) return -CYD_E_RANGE;
    if (len != (p[0] == 1 ? 2 : 1)) return -CYD_E_LENGTH;
    if (!alw || !alw_reply) return -CYD_E_RANGE;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int e = p[0] == 1 && p[1] >= nalw ? -CYD_E_RANGE : 0;
    if (!e && p[0] == 1) { apw_forget(alw[p[1]]); memmove(alw[p[1]], alw[p[1] + 1], (size_t)(nalw - p[1] - 1) * ENT); nalw--; }
    if (!e && p[0] == 2) { nalw = 0; apw_put(NULL, NULL, NULL); }
    if (!e && p[0]) { allowed_save(); ESP_LOGI(TAG, "accept casts: %s forgotten", p[0] == 1 ? "a device" : "every device"); }
    int n = e ? e : allowed_pack(alw_reply);
    xSemaphoreGive(vmtx);
    *out = alw_reply;
    return n;
}

static void ptr(int mask, int x, int y)   /* under vmtx: a PointerEvent at screen x, y, only while ON */
{
    if (st != CYD_VNC_ON || stop_req || !vnc_fw) return;
    int rx = (x - gox) * 16 / gk, ry = (y - goy) * 16 / gk;
    rx = rx < 0 ? 0 : rx >= vnc_fw ? vnc_fw - 1 : rx;
    ry = ry < 0 ? 0 : ry >= vnc_fh ? vnc_fh - 1 : ry;
    uint8_t m[8] = { 5, (uint8_t)mask, (uint8_t)(rx >> 8), (uint8_t)rx, (uint8_t)(ry >> 8), (uint8_t)ry };
    if (input_put(m)) memcpy(lastp, m, 8);
}

static void click(int mask, int x, int y) { ptr(mask, x, y); ptr(0, x, y); }

static void scroll(void)   /* under vmtx, both fingers down: a wheel step (press and release) per SCROLL_PX of their mean */
{
    int mx = (fg[0].x + fg[1].x) / 2, my = (fg[0].y + fg[1].y) / 2;
    for (; my - sy <= -SCROLL_PX; sy -= SCROLL_PX) click(16, mx, my);   /* fingers up: wheel down */
    for (; my - sy >= SCROLL_PX; sy += SCROLL_PX) click(8, mx, my);
    for (; mx - sx <= -SCROLL_PX; sx -= SCROLL_PX) click(64, mx, my);   /* fingers left: wheel right */
    for (; mx - sx >= SCROLL_PX; sx += SCROLL_PX) click(32, mx, my);
}

static void prompt_box(int i, int *x, int *y, int *w, int *h)   /* the approve prompt's buttons, VNC_APPROVE's answers:
                                                               * 0 Deny, 1 Allow this time, 2 Always allow */
{
    int sw, sh; display_size(&sw, &sh);
    *w = sw / 3 - 32; *h = 80; *x = sw * i / 3 + 16; *y = sh - 112;
}

static void save_box(int *x, int *y, int *w, int *h)   /* the password prompt's Save toggle (its button 3) */
{
    int sw, sh; display_size(&sw, &sh);
    *w = sw / 3 - 32; *h = 56; *x = sw / 3 + 16; *y = sh - 184;
}

static int prompt_hit(int x, int y)   /* under vmtx: the button at x, y, or -1 */
{
    if (ask_pw && !prelay) {   /* relayed: no Save toggle */
        int bx, by, bw, bh; save_box(&bx, &by, &bw, &bh);
        if (x >= bx && x < bx + bw && y >= by && y < by + bh) return 3;
    }
    for (int i = 0; i < 3; i++) {
        int bx, by, bw, bh; prompt_box(i, &bx, &by, &bw, &bh);
        if (x >= bx && x < bx + bw && y >= by && y < by + bh) return i;
    }
    return -1;
}

void vnc_touch(uint8_t id, int down, int x, int y)   /* touch is the mouse; under cyd's mtx */
{
    if (id > 1) return;
    int64_t now = esp_timer_get_time() / 1000;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (st == CYD_VNC_ASKING) {   /* only the prompt: a press that starts and ends on one of its buttons answers */
        if (id == 0 && down && !fg[0].down) { fg[0].down = 1; ask_btn = prompt_hit(x, y); }
        else if (id == 0 && !down && fg[0].down) {
            fg[0].down = 0;
            if (ask_btn == 3 && prompt_hit(x, y) == 3) { ask_save = !ask_save; ask_redraw = 1; }
            else if (ask_btn >= 0 && ask_btn == prompt_hit(x, y) && ask_ans < 0 && (!ask_btn || !ask_pw || pass_len))
                ask_ans = ask_btn;   /* allowed with no password typed: nothing */
            ask_btn = -1;
        }
        xSemaphoreGive(vmtx);
        return;
    }
    if (id == 1) {   /* a second finger: no click or drag from the first; scrolling from here */
        if (down && fg[0].down) {
            if (!fg[1].down) {
                if (dragging) ptr(0, fg[0].x, fg[0].y);
                cancel = 1; dragging = corner = 0;
                sx = (fg[0].x + x) / 2; sy = (fg[0].y + y) / 2;
            }
            fg[1].down = 1; fg[1].x = x; fg[1].y = y;
            scroll();
        } else if (!down) fg[1].down = 0;
    } else if (down && !fg[0].down) {   /* the first finger: what it becomes is known when it moves or lifts */
        fg[0].down = 1; fg[0].x = x0 = x; fg[0].y = y0 = y; t_down = now;
        moved = dragging = 0;
        cancel = st != CYD_VNC_ON || fg[1].down;   /* CONNECTING: only the corner stop works */
        corner = x < CORNER_PX && y < CORNER_PX;
        if (fg[1].down) { sx = (x + fg[1].x) / 2; sy = (y + fg[1].y) / 2; }   /* scrolling from the new mean */
    } else if (down) {
        fg[0].x = x; fg[0].y = y;
        if (!moved && (abs(x - x0) > MOVE_PX || abs(y - y0) > MOVE_PX)) {
            moved = 1; corner = 0;
            if (!cancel) { dragging = 1; ptr(1, x0, y0); t_ptr = now; }
        }
        if (fg[1].down) scroll();
        else if (dragging && now - t_ptr >= POINTER_MS) { ptr(1, x, y); t_ptr = now; }
    } else if (fg[0].down) {   /* lifted */
        fg[0].down = 0; corner = 0;
        if (dragging) ptr(0, x, y);
        else if (!cancel) click(now - t_down < TAP_MS ? 1 : 4, x0, y0);
        dragging = 0;
    }
    xSemaphoreGive(vmtx);
}

static void listen_task(void *arg);

static void take(int c, uint32_t ip, int64_t at);

void vnc_tick(int awake)   /* the top-left press held CORNER_MS: stop, sending nothing; a stop's releases not sent in time;
                            * the listener up while VNC_LISTEN is on, the board awake and its Wi-Fi up, else told to go;
                            * its handed-over connection made a cast here (not on its small stack), and its news logged */
{
    static int was_listening, was_err, nomem, was_joined;
    int64_t now = esp_timer_get_time() / 1000;
    int joined = !wifi_cyd_vnc_why(), s = -1, want = awake && joined;
    if (joined != was_joined && (was_joined = joined)) heap_log("Wi-Fi joined");   /* what a cast has to start from */
    xSemaphoreTake(vmtx, portMAX_DELAY);
    want = want && listen_want;
    if (want && !ltsk) {
        lstop = 0;
        if (!room(LSTACK) || xTaskCreate(listen_task, "vnclisten", LSTACK, NULL, 4, &ltsk) != pdPASS) {
            ltsk = NULL;   /* tried again each tick; said once (the status: not listening) */
            if (!nomem) { ESP_LOGW(TAG, "accept casts: not enough memory to listen"); heap_log("listener refused"); }
            nomem = 1;
        } else nomem = 0;
    } else if (!want && ltsk) lstop = 1;
    int c = pend, hw = lhw, err = lerr, listening = lport != 0, rw = lref_why;
    uint32_t ip = pend_ip, rip = lref_ip;
    int64_t at = pend_at;
    pend = -1; lhw = -1; lref_why = 0;
    if (!want && c >= 0) { close(c); c = -1; }
    int fire = corner && fg[0].down && vnc_busy() && now - t_down >= CORNER_MS;
    if (fire) fg[0].down = corner = dragging = 0;
    if (stop_ms && now >= stop_ms) {   /* the send is stuck (a full window): shut it down */
        stop_ms = 0;
        if (stop_req && (s = sock) >= 0) shutting++;
    }
    xSemaphoreGive(vmtx);
    if (c >= 0) take(c, ip, at);
    if (rw) ESP_LOGI(TAG, "cast from %u.%u.%u.%u: refused (%s)", (unsigned)(rip & 255), (unsigned)(rip >> 8 & 255),
                     (unsigned)(rip >> 16 & 255), (unsigned)(rip >> 24), rw == 1 ? "a cast is on" : rw == 2 ? "it just failed" :
                     "not VNC, or too slow");
    if (hw >= 0) ESP_LOGI(TAG, "accept casts: not listening (%d of %d stack bytes never used)", hw, LSTACK);
    if (err != was_err && err) ESP_LOGW(TAG, "accept casts: can't listen on port %d (errno %d): trying again", VNC_LISTEN_PORT, err);
    was_err = err;
    if (listening != was_listening) {   /* VNC_STATE's listening bit: cydscreen's status follows */
        was_listening = listening;
        if (listening) ESP_LOGI(TAG, "accept casts: listening on port %d", vnc_listen_port());
        cyd_cast_state();
    }
    if (fire) stop_cast(CYD_VNC_W_TOUCH);
    if (s < 0) return;
    shutdown(s, SHUT_RDWR);
    xSemaphoreTake(vmtx, portMAX_DELAY);
    shutting--;
    xSemaphoreGive(vmtx);
}

void vnc_mark(int x, int y, int w, int h)   /* the task: vnc_fb's rectangle changed */
{
    if (w <= 0 || h <= 0) return;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (!d_on) { d_x0 = x; d_y0 = y; d_x1 = x + w; d_y1 = y + h; d_on = 1; }
    else {
        if (x < d_x0) d_x0 = x;
        if (y < d_y0) d_y0 = y;
        if (x + w > d_x1) d_x1 = x + w;
        if (y + h > d_y1) d_y1 = y + h;
    }
    xSemaphoreGive(vmtx);
}

int vnc_take(const uint16_t **src, int *sw, int *sh, display_pic *p)
{
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int any = d_on && vnc_fb;
    if (any) {   /* whole 16-pixel source blocks: each lands on an exact output pixel, so passes never leave seams */
        int x0 = d_x0 & ~15, y0 = d_y0 & ~15, x1 = (d_x1 + 15) & ~15, y1 = (d_y1 + 15) & ~15;
        if (x1 > vnc_fw) x1 = vnc_fw;
        if (y1 > vnc_fh) y1 = vnc_fh;
        *src = vnc_fb; *sw = vnc_fw; *sh = vnc_fh;
        *p = (display_pic){ x0, y0, x1 - x0, y1 - y0, gox + x0 * gk / 16, goy + y0 * gk / 16, gk / 16.0f, gk / 16.0f };
        d_on = 0;
    }
    xSemaphoreGive(vmtx);
    return any;
}

/* ---- the task ---- */
static void save_source(void)   /* NVS: the source, and the password only with SAVE (a password without it forgets one) */
{
    char h[64], pw[9]; uint16_t po; int same, sv, pl;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    memcpy(h, host, sizeof h); po = port; same = req_same; sv = req_save; pl = pass_len; memcpy(pw, pass, sizeof pw);
    xSemaphoreGive(vmtx);
    nvs_handle_t nh;
    if (nvs_open("cydvnc", NVS_READWRITE, &nh) != ESP_OK) return;
    nvs_set_str(nh, "host", h);
    nvs_set_u16(nh, "port", po);
    if (pl && sv) nvs_set_str(nh, "pass", pw);
    else if (pl || !same) nvs_erase_key(nh, "pass");
    else {   /* the same source, no password given: the saved one, if any */
        size_t n = sizeof pw;
        if (nvs_get_str(nh, "pass", pw, &n) == ESP_OK) {
            xSemaphoreTake(vmtx, portMAX_DELAY);
            memcpy(pass, pw, sizeof pass); pass_len = (int)strlen(pass);
            xSemaphoreGive(vmtx);
        }
    }
    nvs_commit(nh);
    nvs_close(nh);
    memset(pw, 0, sizeof pw);
}

static void draw_msg(const char *line)   /* black, the line and the stop hint centred; under the fb lock */
{
    int w, h; display_size(&w, &h);
    const char *hint = "Hold the top-left corner 2 s to stop";
    display_lock();
    display_fill_fb(0, 0, w, h, 0);
    display_text((w - display_text_width(line)) / 2, h / 2 - FONT_HEIGHT, line, C_FG, 0);
    display_text((w - display_text_width(hint)) / 2, h / 2 + 8, hint, C_DIM, 0);
    display_unlock();
    display_present();
}

static void centred(int y, const char *t, uint16_t c)   /* under the fb lock: t as plain ASCII, cut to the screen */
{
    int sw, sh; display_size(&sw, &sh);
    char b[96];
    snprintf(b, sizeof b, "%s", t);
    for (char *q = b; *q; q++) if (*q < 0x20 || *q > 0x7E) *q = '?';
    for (size_t k = strlen(b); k && display_text_width(b) > sw - 32;) b[--k] = 0;
    display_text((sw - display_text_width(b)) / 2, y, b, c, 0);
}

static void draw_prompt(void)   /* the approve prompt: who, what "always" means, the three buttons; asking for a password:
                                * its masked field and the Save toggle */
{
    static const char *const label[3] = { "Deny", "Allow this time", "Always allow" };
    int sw, sh; display_size(&sw, &sh);
    char line[96];
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int pw = ask_pw, n = pass_len, sv = ask_save, rel = prelay;
    xSemaphoreGive(vmtx);
    display_lock();
    display_fill_fb(0, 0, sw, sh, 0);
    if (pw) {
        snprintf(line, sizeof line, "Cast from %s: its VNC password?", paddr);
        centred(30, line, C_FG);
        centred(70, "Type it on the Cardputer: Enter allows, Esc denies", C_DIM);
        int fw = 8 * 32 + 32, fx = (sw - fw) / 2;
        display_fill_fb(fx, 110, fw, 56, C_BTN);
        for (int i = 0; i < n; i++) display_fill_fb(fx + 24 + i * 32, 130, 16, 16, C_FG);   /* one dot per character */
        centred(190, "Always allow remembers this address and desktop name", C_DIM);
        centred(225, "(and, with Save, the password).", C_DIM);
        snprintf(line, sizeof line, "No answer in %d s denies it", VNC_PASS_S);
        centred(260, line, C_DIM);
        int x, y, w, h; save_box(&x, &y, &w, &h);
        if (rel) centred(y + (h - FONT_HEIGHT) / 2, "Relayed connection: not saved", C_DIM);   /* its MAC is the relay's */
        else {
            const char *t = sv ? "Save: on" : "Save: off";
            display_fill_fb(x, y, w, h, sv ? C_ACC : C_BTN);
            display_text(x + (w - display_text_width(t)) / 2, y + (h - FONT_HEIGHT) / 2, t, C_FG, sv ? C_ACC : C_BTN);
        }
    } else {
        centred(40, "Cast from", C_DIM);
        centred(80, pname[0] ? pname : "(no desktop name)", C_FG);
        snprintf(line, sizeof line, "at %s?", paddr);
        centred(120, line, C_FG);
        centred(190, "Always allow: this address and desktop name", C_DIM);
        centred(225, "start at once next time. A convenience, not", C_DIM);
        centred(260, "a check of who it is.", C_DIM);
        snprintf(line, sizeof line, "No answer in %d s denies it", VNC_ASK_S);
        centred(310, line, C_DIM);
    }
    for (int i = 0; i < 3; i++) {
        int x, y, w, h; prompt_box(i, &x, &y, &w, &h);
        uint16_t bg = i == 2 ? C_ACC : C_BTN;
        display_fill_fb(x, y, w, h, bg);
        display_text(x + (w - display_text_width(label[i])) / 2, y + (h - FONT_HEIGHT) / 2, label[i], C_FG, bg);
    }
    display_unlock();
    display_present();
}

static int approve(void)   /* an incoming cast after its ServerInit: 0 allowed (remembered, or on the prompt), -1 not */
{
    char ent[ENT];
    snprintf(ent, sizeof ent, "%s|%s", paddr, pname);
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (pw_ans >= 1) {   /* answered on the password prompt: that was the approval; the password worked */
        if (pw_ans == 2) allowed_add(ent);
        int save = pw_ans == 2 && ask_save && !pw_old, rel = prelay;
        if (save && !rel) apw_put(paddr, pass, pmac);
        ask_save = 0;
        xSemaphoreGive(vmtx);
        if (save && rel) ESP_LOGI(TAG, "cast from %s: relayed connection: its password not saved", paddr);
        ESP_LOGI(TAG, "cast from %s: allowed (on the password prompt)", paddr);
        return 0;
    }
    int known = allowed_find(ent) >= 0;
    if (!known && !stop_req) { st = CYD_VNC_ASKING; ask_ans = -1; ask_btn = -1; }
    xSemaphoreGive(vmtx);
    if (known) { ESP_LOGI(TAG, "cast from %s: allowed (remembered)", paddr); return 0; }
    if (stop_req) return -1;
    ESP_LOGI(TAG, "cast from %s: asking", paddr);
    cyd_cast_state();
    draw_prompt();
    for (int t = VNC_ASK_S * 10; t > 0 && ask_ans < 0 && !stop_req; t--) vTaskDelay(pdMS_TO_TICKS(100));
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int a = stop_req ? -2 : ask_ans;
    if (a >= 1) st = CYD_VNC_CONNECTING;
    else if (a > -2) { stop_req = 1; stop_why = CYD_VNC_W_DENIED; }   /* end_cast: IDLE, denied */
    if (a == 2) allowed_add(ent);
    xSemaphoreGive(vmtx);
    if (a == -2) return -1;
    ESP_LOGI(TAG, "cast from %s: %s", paddr, a == 2 ? "allowed always" : a == 1 ? "allowed this time" :
             a == 0 ? "denied" : "denied (no answer)");
    if (a < 1) return -1;
    cyd_cast_state();
    return 0;
}

static int set_sock(int s)   /* -1: a stop came first (s closed) */
{
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int stopped = stop_req;
    if (!stopped) sock = s;
    xSemaphoreGive(vmtx);
    if (stopped) close(s);
    return stopped ? -1 : 0;
}

static int dial(const char *h, uint16_t po)   /* the connected socket, or -1 (failed or stopped) */
{
    struct addrinfo hints = { .ai_family = AF_INET, .ai_socktype = SOCK_STREAM }, *ai = NULL;
    char ps[6]; snprintf(ps, sizeof ps, "%u", po);
    if (getaddrinfo(h, ps, &hints, &ai) || !ai) {   /* lwIP asks mDNS for .local names */
        if (ai) freeaddrinfo(ai);
        return stop_req ? -1 : vnc_fail(CYD_VNC_W_CONNECT, "Can't reach %s:%u (no such host)", h, po);
    }
    int s = socket(AF_INET, SOCK_STREAM, 0);
    if (s < 0) { freeaddrinfo(ai); return vnc_fail(CYD_VNC_W_CONNECT, "Can't reach %s:%u (unreachable)", h, po); }
    if (set_sock(s)) { freeaddrinfo(ai); return -1; }
    fcntl(s, F_SETFL, fcntl(s, F_GETFL, 0) | O_NONBLOCK);
    int err = connect(s, ai->ai_addr, ai->ai_addrlen) ? errno : 0;
    freeaddrinfo(ai);
    if (err == EINPROGRESS) {   /* in 100 ms steps: a stop ends the wait */
        int ready = 0;
        for (int t = 0; t < CONNECT_MS && !ready && !stop_req; t += 100) {
            fd_set w; FD_ZERO(&w); FD_SET(s, &w);
            struct timeval tv = { 0, 100000 };
            ready = select(s + 1, NULL, &w, NULL, &tv) > 0;
        }
        if (stop_req) return -1;
        socklen_t el = sizeof err;
        if (!ready) err = ETIMEDOUT;
        else if (getsockopt(s, SOL_SOCKET, SO_ERROR, &err, &el)) err = errno;
    }
    if (stop_req) return -1;
    if (err) return vnc_fail(CYD_VNC_W_CONNECT, "Can't reach %s:%u (%s)", h, po, err == ECONNREFUSED ? "refused" :
                         err == ETIMEDOUT ? "timed out" : "unreachable");
    fcntl(s, F_SETFL, fcntl(s, F_GETFL, 0) & ~O_NONBLOCK);
    struct timeval tv = { .tv_sec = HANDSHAKE_S };
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    return s;
}

static void tx(const void *d, size_t n)   /* to the server; a send that fails shows up as the next read failing */
{
    xSemaphoreTake(txm, portMAX_DELAY);
    for (const uint8_t *p = d; n;) {
        int r = send(sock, p, n, MSG_NOSIGNAL);
        if (r <= 0) break;
        p += r; n -= (size_t)r;
    }
    xSemaphoreGive(txm);
}

static void send_input(void)   /* the queued input, to the server */
{
    for (;;) {
        uint8_t m[8];
        xSemaphoreTake(vmtx, portMAX_DELAY);
        int any = inq_n > 0;
        if (any) { memcpy(m, inq[inq_r], 8); inq_r = (inq_r + 1) % INQ; inq_n--; }
        xSemaphoreGive(vmtx);
        if (!any) return;
        tx(m, m[0] == 5 ? 6 : 8);
    }
}

static void stats_reset(int64_t now)
{
    memset(&cs, 0, sizeof cs); memset(vnc_rects, 0, sizeof vnc_rects); cs.t0 = now;
    __atomic_store_n(&vnc_blit_us, 0, __ATOMIC_RELAXED);
}

static void stats(int64_t now)   /* the task, ON: one line, and counting again */
{
    int64_t dt = now - cs.t0;
    uint32_t blit = __atomic_load_n(&vnc_blit_us, __ATOMIC_RELAXED);
    unsigned *k = vnc_rects;
    ESP_LOGI(TAG, "cast stats: %u.%u updates/s, %u rects/s, %u KB/s; time in net %u%%, decode %u%%, blit %u%%; rects jpeg %u "
             "zlib %u raw %u copy %u fill %u; %s", (unsigned)(cs.upd * 10000000LL / dt / 10), (unsigned)(cs.upd * 10000000LL / dt % 10),
             (unsigned)(cs.rects * 1000000LL / dt), (unsigned)(cs.bytes * 1000000LL / 1024 / dt), (unsigned)(cs.net * 100 / dt),
             (unsigned)(cs.dec * 100 / dt), (unsigned)(blit * 100LL / dt), k[VNC_RK_JPEG], k[VNC_RK_ZLIB], k[VNC_RK_RAW],
             k[VNC_RK_COPY], k[VNC_RK_FILL], cu == 1 ? "continuous updates" : "requests");
    stats_reset(now);
}

static int read_n(int s, void *dst, size_t n)   /* exactly n bytes, or -1; while ON, the queued input goes between reads */
{
    for (uint8_t *d = dst; n;) {
        int on = st == CYD_VNC_ON;
        if (on) send_input();
        if (on && stop_req) return -1;   /* a stop: its releases are sent; the cast ends (end_cast closes) */
        if (pre_dl) {   /* an incoming cast before its ServerInit: one deadline for all its reads */
            int64_t left = pre_dl - esp_timer_get_time() / 1000;
            if (left <= 0) return -1;
            struct timeval tv = { .tv_sec = left / 1000, .tv_usec = (left % 1000) * 1000 };
            setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
        }
        int64_t t = esp_timer_get_time();
        int r = recv(s, d, n, 0);
        int64_t t2 = esp_timer_get_time();
        cs.net += t2 - t;
        if (r > 0) cs.bytes += (uint32_t)r;
        if (on && t2 - cs.t0 >= VNC_STATS_S * 1000000LL) stats(t2);
        if (r < 0 && on && (errno == EAGAIN || errno == EWOULDBLOCK)) continue;   /* POLL_MS passed */
        if (r <= 0) return -1;
        d += r; n -= (size_t)r;
    }
    return 0;
}

int vnc_read(void *dst, size_t n)   /* the task: exactly n bytes from the server, or -1 (LOST, unless a stop) */
{
    if (!read_n(sock, dst, n)) return 0;
    if (incoming && pre_dl && esp_timer_get_time() / 1000 >= pre_dl)
        return vnc_fail(CYD_VNC_W_PROTOCOL, "The cast from %s didn't start in time", paddr);
    return vnc_fail(CYD_VNC_W_LOST, "Lost %s", incoming ? paddr : name[0] ? name : host);   /* incoming: never its name */
}

static int skip(uint32_t n)   /* n bytes from the server, dropped (512 at a time: the task's stack is internal RAM) */
{
    uint8_t b[512];
    for (uint32_t k; n; n -= k)
        if (vnc_read(b, k = n < sizeof b ? n : sizeof b)) return -1;
    return 0;
}

static uint16_t be16(const uint8_t *p) { return (uint16_t)(p[0] << 8 | p[1]); }
static uint32_t be32(const uint8_t *p) { return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3]; }

static int read_text(char *t, size_t cap)   /* u32 length, then text: the first cap - 1 bytes kept */
{
    uint8_t l[4];
    if (vnc_read(l, 4)) return -1;
    uint32_t n = be32(l), k = n < cap - 1 ? n : (uint32_t)cap - 1;
    if (n > 4096) return vnc_fail(CYD_VNC_W_PROTOCOL, "Bad reason from the server");
    if (vnc_read(t, k) || skip(n - k)) return -1;
    t[k] = 0;
    return 0;
}

static void request(int incremental)   /* a FramebufferUpdateRequest for the whole desktop, at most 60 a second */
{
    static int64_t last;
    int64_t wait = last + REQ_MS - esp_timer_get_time() / 1000;
    if (wait > 0) vTaskDelay(pdMS_TO_TICKS(wait));
    last = esp_timer_get_time() / 1000;
    uint8_t m[10] = { 3, (uint8_t)incremental, 0, 0, 0, 0, (uint8_t)(vnc_fw >> 8), (uint8_t)vnc_fw, (uint8_t)(vnc_fh >> 8), (uint8_t)vnc_fh };
    tx(m, sizeof m);
}

static void top_up(void)   /* without ContinuousUpdates: incremental requests in flight up to PIPE */
{
    for (; !cu && outq < PIPE; outq++) request(1);
}

static void cu_enable(int on)   /* EnableContinuousUpdates for the whole desktop */
{
    uint8_t m[10] = { 150, (uint8_t)on, 0, 0, 0, 0, (uint8_t)(vnc_fw >> 8), (uint8_t)vnc_fw, (uint8_t)(vnc_fh >> 8), (uint8_t)vnc_fh };
    tx(m, sizeof m);
}

static int set_size(int w, int h)   /* vnc_fb for a w x h desktop, black, and its place on the (black) screen */
{
    if (!w || !h || w > 4096 || h > 4096 || w * h > 2560 * 1600)
        return vnc_fail(CYD_VNC_W_SIZE, "Desktop %dx%d is too big (largest 2560x1600 or the same area)", w, h);
    display_lock();   /* the flush may be reading the old one */
    xSemaphoreTake(vmtx, portMAX_DELAY);
    uint16_t *old = vnc_fb; vnc_fb = NULL; d_on = 0;
    xSemaphoreGive(vmtx);
    display_unlock();
    free(old);   /* before the new one: two 8 MB desktops at once could fail */
    uint16_t *nb = heap_caps_malloc((size_t)w * h * 2, MALLOC_CAP_SPIRAM);
    if (!nb) return vnc_fail(CYD_VNC_W_SIZE, "Not enough memory for %dx%d", w, h);
    memset(nb, 0, (size_t)w * h * 2);
    int sw, sh; display_size(&sw, &sh);   /* the whole screen: no key bar during a cast */
    int k = sw * 16 / w < sh * 16 / h ? sw * 16 / w : sh * 16 / h;   /* the scale in 1/16 steps (the PPA's) */
    if (k > MAX_K) k = MAX_K;
    display_lock();
    xSemaphoreTake(vmtx, portMAX_DELAY);
    vnc_fb = nb; vnc_fw = w; vnc_fh = h;
    gk = k; gox = (sw - w * k / 16) / 2; goy = (sh - h * k / 16) / 2;
    xSemaphoreGive(vmtx);
    display_fill_fb(0, 0, sw, sh, 0);
    display_unlock();
    display_present();
    ESP_LOGI(TAG, "desktop %dx%d -> %dx%d at %d,%d (x%d/16)", w, h, w * k / 16, h * k / 16, gox, goy, k);
    return 0;
}

static void vnc_auth(const uint8_t ch[16], uint8_t out[16])
{
    /* VNC auth: the password, cut at 8 and zero-padded, each byte's bits mirrored, is the DES key; the 16-byte
     * challenge is encrypted as two ECB blocks */
    uint8_t key[8] = { 0 };
    for (int i = 0; i < 8 && i < pass_len; i++) {
        uint8_t b = (uint8_t)pass[i], r = 0;
        for (int k = 0; k < 8; k++) r |= (uint8_t)(((b >> k) & 1) << (7 - k));
        key[i] = r;
    }
    mbedtls_des_context d; mbedtls_des_init(&d); mbedtls_des_setkey_enc(&d, key);
    mbedtls_des_crypt_ecb(&d, ch, out); mbedtls_des_crypt_ecb(&d, ch + 8, out + 8); mbedtls_des_free(&d);
    memset(key, 0, sizeof key);
}

static void encodings(void)   /* SetEncodings: Tight, ZRLE, CopyRect, Raw, DesktopSize, LastRect, ContinuousUpdates, Fence,
                               * Tight compression level 6 (a slow link: fewer bytes) and, until a JPEG is refused this
                               * cast, JPEG quality 6 (without it Tight sends zlib) */
{
    static const int32_t enc[] = { 7, 16, 1, 0, -223, -224, -313, -312, -250, -26 };
    size_t k = sizeof enc / sizeof enc[0] - (vnc_jpeg_off ? 1 : 0);
    uint8_t se[4 + sizeof enc] = { 2, 0, 0, (uint8_t)k };
    for (size_t i = 0; i < k; i++)
        for (int b = 0; b < 4; b++) se[4 + 4 * i + b] = (uint8_t)((uint32_t)enc[i] >> (24 - 8 * b));
    tx(se, 4 + 4 * k);
}

void vnc_jpeg_bad(void)
{
    if (vnc_jpeg_off) return;
    vnc_jpeg_off = 1;
    ESP_LOGW(TAG, "a JPEG from the cast was refused: JPEG off for this cast (Tight sends zlib from now on)");
}

static int in_pass(void)   /* an incoming cast's server asks for its VNC password: the one saved for its address, or the
                            * prompt's (typed on cp0's keyboard or sent with VNC_APPROVE) into pass; 0, or -1 (denied, no
                            * answer or a stop). Nothing goes to the server meanwhile: it waits for the security type */
{
    char pw[9];
    xSemaphoreTake(vmtx, portMAX_DELAY);
    /* only for a device allowed always, from the MAC it was saved from; never relayed (the MAC would be the relay's) */
    pw_old = !prelay && allowed_addr(paddr) && apw_get(paddr, pmac, pw);
    if (pw_old) { memcpy(pass, pw, sizeof pass); pass_len = (int)strlen(pass); }
    else if (!stop_req) { st = CYD_VNC_ASKING; ask_pw = 1; ask_save = 0; ask_ans = -1; ask_btn = -1; ask_redraw = 0; }
    xSemaphoreGive(vmtx);
    memset(pw, 0, sizeof pw);
    if (pw_old) { ESP_LOGI(TAG, "cast from %s: its saved password", paddr); return 0; }
    if (stop_req) return -1;
    ESP_LOGI(TAG, "cast from %s: asking for its password", paddr);
    pre_dl = 0;   /* the prompt's wait is its own */
    cyd_cast_state();
    draw_prompt();
    for (int t = VNC_PASS_S * 10; t > 0 && ask_ans < 0 && !stop_req; t--) {
        vTaskDelay(pdMS_TO_TICKS(100));
        if (ask_redraw) { ask_redraw = 0; draw_prompt(); }
    }
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int a = stop_req ? -2 : ask_ans;
    ask_pw = 0;
    if (a >= 1) { st = CYD_VNC_CONNECTING; pw_ans = a; }
    else if (a > -2) { stop_req = 1; stop_why = CYD_VNC_W_DENIED; }
    xSemaphoreGive(vmtx);
    if (a == -2) return -1;
    ESP_LOGI(TAG, "cast from %s: %s", paddr, a == 2 ? "allowed always (password given)" : a == 1 ?
             "allowed this time (password given)" : a == 0 ? "denied" : "denied (no answer)");
    if (a < 1) return -1;
    pre_dl = esp_timer_get_time() / 1000 + VNC_FIRST_S * 1000LL;   /* the rest of its handshake: bounded again */
    cyd_cast_state();
    char line[96];
    snprintf(line, sizeof line, "Cast from %s...", paddr);
    draw_msg(line);
    return 0;
}

static int handshake(void)   /* after the version: security, ClientInit, ServerInit, our pixel format and encodings */
{
    tx("RFB 003.008\n", 12);
    uint8_t n, types[255];
    char r[sizeof reason];
    if (vnc_read(&n, 1)) return -1;
    if (!n) return read_text(r, sizeof r) ? -1 : vnc_fail(CYD_VNC_W_PROTOCOL, "%s", r[0] ? r : "The server refused the connection");
    if (vnc_read(types, n)) return -1;
    int none = memchr(types, 1, n) != NULL, vnc = memchr(types, 2, n) != NULL;
    if (incoming && !none && vnc && in_pass()) return -1;
    uint8_t pick = none ? 1 : vnc && (pass_len || incoming) ? 2 : 0;
    if (!pick) return vnc ? vnc_fail(CYD_VNC_W_PASSWORD, "This source needs its password")
                          : vnc_fail(CYD_VNC_W_SECURITY, "This server's login isn't supported (VNC password only)");
    tx(&pick, 1);
    if (pick == 2) {
        uint8_t ch[16], out[16];
        if (vnc_read(ch, 16)) return -1;
        vnc_auth(ch, out);
        tx(out, 16);
        memset(out, 0, sizeof out);
    }
    uint8_t m[24];
    if (vnc_read(m, 4)) return -1;
    if (be32(m)) {
        if (incoming && pw_old) {   /* the saved one no longer works: asked again next time */
            xSemaphoreTake(vmtx, portMAX_DELAY);
            apw_put(paddr, NULL, NULL);
            xSemaphoreGive(vmtx);
        }
        return read_text(r, sizeof r) ? -1 : vnc_fail(CYD_VNC_W_AUTH, "%s", r[0] ? r : "Wrong password");
    }
    tx("\1", 1);   /* ClientInit: shared */
    /* ServerInit: u16 w, u16 h, the server's pixel format (ours replaces it), u32 name length, name */
    if (vnc_read(m, 24)) return -1;
    uint32_t nl = be32(m + 20);
    if (nl > 4096) return vnc_fail(CYD_VNC_W_PROTOCOL, "Bad desktop name from the server");
    char nm[sizeof name];
    uint32_t k = nl < sizeof nm - 1 ? nl : (uint32_t)sizeof nm - 1;
    if (vnc_read(nm, k) || skip(nl - k)) return -1;
    nm[k] = 0;
    xSemaphoreTake(vmtx, portMAX_DELAY);
    memcpy(incoming ? pname : name, nm, sizeof name);
    xSemaphoreGive(vmtx);
    pre_dl = 0;   /* the prompt's wait is its own */
    int denied = incoming && approve();   /* nothing asked of the server, nothing read, until it is allowed */
    if (incoming) {   /* its password is done with (no reconnect); outgoing casts keep theirs for one */
        xSemaphoreTake(vmtx, portMAX_DELAY);
        memset(pass, 0, sizeof pass); pass_len = 0;
        xSemaphoreGive(vmtx);
    }
    if (denied) return -1;
    if (set_size(be16(m), be16(m + 2))) return -1;
    /* SetPixelFormat: RGB565 little-endian, the panel's */
    static const uint8_t pf[20] = { 0, 0, 0, 0, 16, 16, 0, 1, 0, 31, 0, 63, 0, 31, 11, 5, 0, 0, 0, 0 };
    tx(pf, sizeof pf);
    encodings();
    request(0);
    return 0;
}

static int update(int *full)   /* one FramebufferUpdate into vnc_fb; 0, or -1 after vnc_fail. full: DesktopSize came */
{
    uint8_t m[12];
    if (vnc_read(m, 3)) return -1;
    for (int i = 0, n = be16(m + 1); i < n; i++) {
        if (vnc_read(m, 12)) return -1;
        int x = be16(m), y = be16(m + 2), w = be16(m + 4), h = be16(m + 6), enc = (int32_t)be32(m + 8);
        if (enc == -224) break;   /* LastRect */
        if (enc == -223) {        /* DesktopSize */
            if (set_size(w, h)) return -1;
            cyd_cast_state();
            *full = 1;
            continue;
        }
        if (x + w > vnc_fw || y + h > vnc_fh) return vnc_fail(CYD_VNC_W_PROTOCOL, "Bad rectangle from the server");
        cs.rects++;
        if (enc == 0) {   /* Raw: row by row */
            vnc_rects[VNC_RK_RAW]++;
            for (int j = 0; j < h; j++)
                if (vnc_read(vnc_fb + (size_t)(y + j) * vnc_fw + x, (size_t)w * 2)) return -1;
        } else if (enc == 1) {   /* CopyRect: rows in the order that never reads one already overwritten */
            vnc_rects[VNC_RK_COPY]++;
            if (vnc_read(m, 4)) return -1;
            int sx = be16(m), sy = be16(m + 2);
            if (sx + w > vnc_fw || sy + h > vnc_fh) return vnc_fail(CYD_VNC_W_PROTOCOL, "Bad rectangle from the server");
            for (int j = 0; j < h; j++) {
                int r = sy < y ? h - 1 - j : j;
                memmove(vnc_fb + (size_t)(y + r) * vnc_fw + x, vnc_fb + (size_t)(sy + r) * vnc_fw + sx, (size_t)w * 2);
            }
        } else if (enc == 7) {
            if (vnc_tight(x, y, w, h)) return -1;
        } else if (enc == 16) {
            if (vnc_zrle(x, y, w, h)) return -1;
        } else return vnc_fail(CYD_VNC_W_PROTOCOL, "Unexpected encoding %d", enc);
        vnc_mark(x, y, w, h);
    }
    return 0;
}

static int digits3(const uint8_t *p) { return p[0] >= '0' && p[0] <= '9' && p[1] >= '0' && p[1] <= '9' && p[2] >= '0' && p[2] <= '9'; }

static int greet(int s, const char *h, int retry)   /* version, handshake: 0 and ON, or -1 (failed or stopped); retry: no
                                                     * version yet is a loss */
{
    vncdec_reset();
    /* ProtocolVersion "RFB xxx.yyy\n": 3.8 and up (Apple's 3.889 counts as 3.8); newer majors (RealVNC's 4.1, 5.0)
     * speak 3.8 to a 3.8 client */
    uint8_t v[12];
    if (read_n(s, v, sizeof v))
        return stop_req ? -1 : retry ? vnc_fail(CYD_VNC_W_LOST, "Lost %s", name[0] ? name : h)
                                     : vnc_fail(CYD_VNC_W_PROTOCOL, "Not a VNC server");
    if (memcmp(v, "RFB ", 4) || v[7] != '.' || v[11] != '\n' || !digits3(v + 4) || !digits3(v + 8))
        return vnc_fail(CYD_VNC_W_PROTOCOL, "Not a VNC server");
    struct timeval hs = { .tv_sec = HANDSHAKE_S };   /* an incoming one had VNC_FIRST_S for its version */
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &hs, sizeof hs);
    int maj = (v[4] - '0') * 100 + (v[5] - '0') * 10 + (v[6] - '0'), min = (v[8] - '0') * 100 + (v[9] - '0') * 10 + (v[10] - '0');
    if (maj < 3 || (maj == 3 && !(min == 889 || (min >= 8 && min < 100))))
        return vnc_fail(CYD_VNC_W_PROTOCOL, "VNC version %d.%d isn't supported", maj, min);
    if (handshake()) return -1;
    /* from now on recv wakes every POLL_MS to send queued input, and a dead link is found by TCP keepalive: 5 s idle,
     * 3 probes 2 s apart */
    struct timeval tv = { .tv_usec = POLL_MS * 1000 };
    setsockopt(s, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    int on = 1, idle = 5, intvl = 2, cnt = 3;
    setsockopt(s, SOL_SOCKET, SO_KEEPALIVE, &on, sizeof on);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPIDLE, &idle, sizeof idle);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPINTVL, &intvl, sizeof intvl);
    setsockopt(s, IPPROTO_TCP, TCP_KEEPCNT, &cnt, sizeof cnt);
    xSemaphoreTake(vmtx, portMAX_DELAY);
    if (!stop_req) { st = CYD_VNC_ON; why = CYD_VNC_W_NONE; reason[0] = 0; input_reset(); }   /* nothing from before */
    xSemaphoreGive(vmtx);
    stats_reset(esp_timer_get_time());
    heap_log("cast on");
    cyd_cast_state();
    return 0;
}

static int connect_once(const char *h, uint16_t po, int retry)   /* dial, then greet */
{
    int s = dial(h, po);
    return s < 0 ? -1 : greet(s, h, retry);
}

static void serve(void)   /* the server's messages, until a read fails or the server breaks a rule (vnc_fail) */
{
    outq = 1; cu = cu_n = 0;   /* the handshake's request is in flight */
    top_up();
    for (int full = 0;;) {
        uint8_t t, m[7];
        if (vnc_read(&t, 1)) return;
        if (t == 0) {   /* FramebufferUpdate */
            if (outq) outq--;
            top_up();   /* at its header: the server works on the next one meanwhile; never more than PIPE ahead.
                         * The stream stays in order, so CopyRect and DesktopSize land as the server meant them */
            int64_t a = esp_timer_get_time(), n0 = cs.net;
            if (update(&full)) return;
            cs.dec += esp_timer_get_time() - a - (cs.net - n0); cs.upd++;
            if (full && cu == 1) { cu_enable(0); cu = 2; }   /* DesktopSize: off, on again for the new size at its End */
            cyd_cast_dirty();
            if (vnc_jpeg_off == 1) { vnc_jpeg_off = 2; encodings(); full = 1; }   /* without JPEG now, and the whole desktop again */
            if (full) { request(0); outq++; }
            full = 0;
        } else if (t == 150) {   /* EndOfContinuousUpdates: the server has them (its answer to SetEncodings), or our off is done */
            if (cu_n < CU_MAX) { cu_enable(1); cu = 1; cu_n++; }
            else if (cu) { cu = 0; top_up(); }
        } else if (t == 248) {   /* Fence: a request goes back with its payload, the Request bit cleared and only the flags
                                  * we know; its blocks and syncs hold already, everything is handled in order */
            uint8_t f[9 + 64] = { 248 };
            if (vnc_read(f + 1, 8)) return;
            if (f[8] > 64) { vnc_fail(CYD_VNC_W_PROTOCOL, "Bad fence from the server"); return; }
            if (vnc_read(f + 9, f[8])) return;
            if (f[4] & 0x80) { f[4] = f[5] = f[6] = 0; f[7] &= 7; tx(f, 9u + f[8]); }
        } else if (t == 1) {   /* SetColourMapEntries: not for true colour */
            if (vnc_read(m, 5) || skip(6u * be16(m + 3))) return;
        } else if (t == 2) {   /* Bell */
        } else if (t == 3) {   /* ServerCutText */
            if (vnc_read(m, 7) || skip(be32(m + 3))) return;
        } else {
            vnc_fail(CYD_VNC_W_PROTOCOL, "Unexpected message %d", t);
            return;
        }
    }
}

static const char *const wifi_why[] = { "", "The board's Wi-Fi is off", "The board has no Wi-Fi network set",
                                        "The board hasn't joined its Wi-Fi network yet" };

static void drop_cast_sock(void);
static void drop_fb(void);

static int reconnect(const char *h, uint16_t po)   /* after a loss while ON: 0 and ON again, or -1 (failed or stopped) */
{
    static const int backoff_s[] = { 1, 2, 4, 8, 15 };
    char nm[sizeof name], line[96];
    drop_cast_sock();
    drop_fb();
    xSemaphoreTake(vmtx, portMAX_DELAY);
    memcpy(nm, name[0] ? name : host, sizeof nm);
    if (!stop_req) { st = CYD_VNC_CONNECTING; why = CYD_VNC_W_LOST; snprintf(reason, sizeof reason, "Lost %.60s: reconnecting", nm); }
    fwhy = 0;
    xSemaphoreGive(vmtx);
    cyd_cast_state();
    snprintf(line, sizeof line, "Reconnecting to %s...", nm);
    draw_msg(line);
    int64_t t0 = esp_timer_get_time() / 1000;
    for (int i = 0;; i++) {   /* i 0: the Wi-Fi at the loss, no attempt */
        int w = wifi_cyd_vnc_why();
        if (w == CYD_VNC_W_WIFI_OFF || w == CYD_VNC_W_WIFI_UNSET) return vnc_fail(w, "%s", wifi_why[w]);
        if (i && w != CYD_VNC_W_NOT_JOINED) {
            if (!connect_once(h, po, 1)) return 0;
            if (stop_req || (fwhy != CYD_VNC_W_CONNECT && fwhy != CYD_VNC_W_LOST)) return -1;   /* AUTH, SIZE...: at once */
            drop_cast_sock();
            xSemaphoreTake(vmtx, portMAX_DELAY);
            fwhy = 0;
            xSemaphoreGive(vmtx);
        }
        if (esp_timer_get_time() / 1000 - t0 >= VNC_RETRY_S * 1000LL) return vnc_fail(CYD_VNC_W_LOST, "Lost %s", nm);
        for (int t = backoff_s[i < 4 ? i : 4] * 10; t > 0 && !stop_req; t--) vTaskDelay(pdMS_TO_TICKS(100));
        if (stop_req) return -1;
    }
}

static void session_in(void)   /* an incoming cast: its socket is the cast's already; no reconnect */
{
    char line[96];
    ESP_LOGI(TAG, "cast from %s: accepted", paddr);
    cyd_cast_state();   /* CONNECTING: sent here, not on the listener's stack */
    snprintf(line, sizeof line, "Cast from %s...", paddr);
    draw_msg(line);
    if (!greet(sock, paddr, 0)) serve();
    else if (fwhy == CYD_VNC_W_AUTH) {   /* a wrong password: said on the board too, a moment */
        draw_msg(freason);
        for (int t = 30; t > 0 && !stop_req; t--) vTaskDelay(pdMS_TO_TICKS(100));
    }
}

static void session(void)
{
    char h[64], line[96]; uint16_t po;
    vnc_jpeg_off = 0;
    wifi_cyd_fast(1);   /* end_cast turns it back */
    if (incoming) { heap_log("cast comes in"); session_in(); return; }
    xSemaphoreTake(vmtx, portMAX_DELAY);
    memcpy(h, host, sizeof h); po = port;
    xSemaphoreGive(vmtx);
    heap_log("cast starts");
    save_source();
    int w = wifi_cyd_vnc_why();
    if (w) { vnc_fail(w, "%s", wifi_why[w]); return; }
    if (stop_req) return;
    snprintf(line, sizeof line, "Connecting to %s:%u...", h, po);
    draw_msg(line);
    if (connect_once(h, po, 0)) return;   /* failures before the first ON are never retried */
    do serve();
    while (!stop_req && fwhy == CYD_VNC_W_LOST && !reconnect(h, po));
}

static int drop_sock(void)   /* the socket, no longer the cast's: after a vnc_stop's shutdown of it is done */
{
    for (;;) {
        xSemaphoreTake(vmtx, portMAX_DELAY);
        int s = sock, wait = shutting;
        if (!wait) sock = -1;
        xSemaphoreGive(vmtx);
        if (!wait) return s;
        vTaskDelay(pdMS_TO_TICKS(1));
    }
}

static void drop_cast_sock(void)   /* the cast's socket closed; under txm, with the sends */
{
    int s = drop_sock();
    if (s < 0) return;
    xSemaphoreTake(txm, portMAX_DELAY);
    close(s);
    xSemaphoreGive(txm);
}

static void drop_fb(void)   /* vnc_fb freed */
{
    display_lock();   /* the flush may be reading vnc_fb */
    xSemaphoreTake(vmtx, portMAX_DELAY);
    uint16_t *old = vnc_fb; vnc_fb = NULL; d_on = 0;
    xSemaphoreGive(vmtx);
    display_unlock();
    free(old);
}

static void end_cast(void)   /* every end: the socket closed, the password wiped, the screen given back, the state sent */
{
    xSemaphoreTake(vmtx, portMAX_DELAY);   /* ended while ON, not lost: the releases still go, if the server takes them */
    int flush = st == CYD_VNC_ON && fwhy != CYD_VNC_W_LOST && sock >= 0;
    if (flush && !stop_req) release_all();
    flush = flush && inq_n;
    int s = sock;
    xSemaphoreGive(vmtx);
    if (flush) {
        struct timeval tv = { .tv_usec = STOP_FLUSH_MS * 1000 };
        setsockopt(s, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
        send_input();
    }
    drop_cast_sock();
    wifi_cyd_fast(0);
    drop_fb();
    vncdec_reset();
    display_jpeg_trim();
    xSemaphoreTake(vmtx, portMAX_DELAY);
    memset(pass, 0, sizeof pass); pass_len = 0; ask_pw = ask_save = 0;
    tsk = NULL;   /* with the state: a start from now on creates a new task (this one only exits) */
    pre_dl = 0;
    if (incoming && (fwhy || (stop_req && stop_why == CYD_VNC_W_DENIED))) {   /* failed or denied: not again at once */
        cool_ip = pip; cool_until = esp_timer_get_time() / 1000 + VNC_COOL_S * 1000LL;
    }
    if (stop_req) { st = CYD_VNC_IDLE; why = stop_why; reason[0] = 0; }
    else if (fwhy) { st = CYD_VNC_FAILED; why = fwhy; memcpy(reason, freason, sizeof reason); }
    else if (vnc_busy()) { st = CYD_VNC_FAILED; why = CYD_VNC_W_PROTOCOL; snprintf(reason, sizeof reason, "The cast ended"); }
    xSemaphoreGive(vmtx);
    ESP_LOGI(TAG, "cast task: %u of its %d stack bytes never used", (unsigned)uxTaskGetStackHighWaterMark(NULL), STACK);
    heap_log("cast ends");
    cyd_cast_ended();
    cyd_cast_state();   /* after the screen is back: cydscreen's redraw lands on top */
}

static void vnc_task(void *arg)   /* one cast, then it deletes itself */
{
    (void)arg;
    session();
    end_cast();
    vTaskDelete(NULL);
}

static void take(int c, uint32_t ip, int64_t at)   /* vnc_tick: the listener's connection (its version peeked) made the
                                                   * cast's: a task for it; or closed */
{
    const uint8_t *b = (const uint8_t *)&ip;
    uint8_t mac[6] = { 0 };
    int rel = wifi_cyd_peer(ip, mac) != 0;   /* before vmtx: it waits for lwIP's task */
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int ok = !tsk && !vnc_busy();   /* tsk: the last cast's task still exiting */
    if (ok) {
        incoming = 1; pip = ip; gen++; prelay = rel; memcpy(pmac, mac, 6); pname[0] = 0; ask_pw = ask_save = 0; pw_ans = pw_old = 0;
        snprintf(paddr, sizeof paddr, "%u.%u.%u.%u", b[0], b[1], b[2], b[3]);
        memset(pass, 0, sizeof pass); pass_len = 0;
        st = CYD_VNC_CONNECTING; why = CYD_VNC_W_NONE; reason[0] = 0; stop_req = 0; fwhy = 0; vnc_fw = vnc_fh = 0;
        sock = c; pre_dl = at + VNC_FIRST_S * 1000LL;   /* the same deadline the listener's peek began */
        input_reset();
        if (!room(STACK) || xTaskCreate(vnc_task, "vnc", STACK, NULL, 5, &tsk) != pdPASS) {
            tsk = NULL; sock = -1; ok = -1; pre_dl = 0;
            st = CYD_VNC_FAILED; why = CYD_VNC_W_SIZE;
            snprintf(reason, sizeof reason, "Not enough memory to start a cast");
        }
    }
    xSemaphoreGive(vmtx);
    if (ok > 0) return;   /* the task logs it and sends CONNECTING */
    close(c);
    ESP_LOGI(TAG, "cast from %u.%u.%u.%u: refused (%s)", b[0], b[1], b[2], b[3], ok ? "not enough memory" : "a cast is on");
    if (ok) { heap_log("cast refused"); cyd_cast_state(); }
}

static int listen_open(void)   /* the listening socket (lport set), or -1 (lerr set) */
{
    int s = socket(AF_INET, SOCK_STREAM, 0), one = 1;
    struct sockaddr_in a = { .sin_family = AF_INET, .sin_port = htons(VNC_LISTEN_PORT), .sin_addr.s_addr = htonl(INADDR_ANY) };
    socklen_t al = sizeof a;
    if (s >= 0) setsockopt(s, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    int bad = s < 0 || bind(s, (struct sockaddr *)&a, sizeof a) || listen(s, 1) || getsockname(s, (struct sockaddr *)&a, &al);
    int e = bad ? errno : 0;
    if (bad && s >= 0) close(s);
    xSemaphoreTake(vmtx, portMAX_DELAY);
    lerr = bad ? (e ? e : -1) : 0;
    lport = bad ? 0 : ntohs(a.sin_port);
    xSemaphoreGive(vmtx);
    return bad ? -1 : s;
}

static int refuse(int c, uint32_t ip, int w)   /* under vmtx: c closed, for vnc_tick to log; 0. Cooling down (2) or not
                                                * VNC (3): the address cools (again: a connect loop stays out) */
{
    close(c);
    lref_ip = ip; lref_why = w;
    if (w >= 2) { cool_ip = ip; cool_until = esp_timer_get_time() / 1000 + VNC_COOL_S * 1000LL; }
    return 0;
}

static int peeked(int c, int64_t dl)   /* 1 once 12 bytes starting "RFB 0" wait unread, before dl (ms); else 0 */
{
    uint8_t v[12];
    for (;;) {
        int64_t left = dl - esp_timer_get_time() / 1000;
        if (left <= 0) return 0;
        fd_set r; FD_ZERO(&r); FD_SET(c, &r);
        struct timeval tv = { .tv_sec = left / 1000, .tv_usec = (left % 1000) * 1000 };
        if (select(c + 1, &r, NULL, NULL, &tv) <= 0 || lstop) return 0;
        int n = recv(c, v, sizeof v, MSG_PEEK | MSG_DONTWAIT);
        if (n <= 0 || memcmp(v, "RFB 0", n < 5 ? (size_t)n : 5)) return 0;   /* closed, or not VNC */
        if (n == (int)sizeof v) return 1;
        vTaskDelay(pdMS_TO_TICKS(50));   /* part of it: select would say readable at once */
    }
}

static void listen_task(void *arg)   /* Accept casts: TCP VNC_LISTEN_PORT, one connection at a time, until vnc_tick says go.
                                      * Sockets only: the cast task and vnc_tick do the rest (this stack is small) */
{
    (void)arg;
    int s = -1, back = 1000;
    int64_t retry = 0, last = -VNC_GAP_MS;
    while (!lstop) {
        int64_t now = esp_timer_get_time() / 1000;
        if (s < 0 && now >= retry && (s = listen_open()) < 0) { retry = now + back; back = back < 16000 ? back * 2 : 30000; }
        if (s >= 0) back = 1000;
        if (s < 0 || now - last < VNC_GAP_MS) { vTaskDelay(pdMS_TO_TICKS(100)); continue; }
        fd_set r; FD_ZERO(&r); FD_SET(s, &r);
        struct timeval tv = { 0, 200000 };
        if (select(s + 1, &r, NULL, NULL, &tv) <= 0) continue;
        struct sockaddr_in p; socklen_t pl = sizeof p;
        int c = accept(s, (struct sockaddr *)&p, &pl);
        if (c < 0) continue;
        last = esp_timer_get_time() / 1000;
        uint32_t ip = p.sin_addr.s_addr;
        xSemaphoreTake(vmtx, portMAX_DELAY);
        int ok = tsk || vnc_busy() || pend >= 0 ? refuse(c, ip, 1) : ip == cool_ip && last < cool_until ? refuse(c, ip, 2) : 1;
        xSemaphoreGive(vmtx);
        if (!ok) continue;
        ok = peeked(c, last + VNC_FIRST_S * 1000LL);
        xSemaphoreTake(vmtx, portMAX_DELAY);
        if (!ok) refuse(c, ip, 3);
        else if (tsk || vnc_busy() || pend >= 0) refuse(c, ip, 1);
        else { pend = c; pend_ip = ip; pend_at = last; }   /* vnc_tick makes it a cast */
        xSemaphoreGive(vmtx);
    }
    if (s >= 0) close(s);
    xSemaphoreTake(vmtx, portMAX_DELAY);
    lport = 0; lerr = 0; ltsk = NULL; lhw = (int)uxTaskGetStackHighWaterMark(NULL);   /* vnc_tick may start another now */
    xSemaphoreGive(vmtx);
    vTaskDelete(NULL);
}

int vnc_listen_port(void)
{
    xSemaphoreTake(vmtx, portMAX_DELAY);
    int p = lport;
    xSemaphoreGive(vmtx);
    return p;
}

void vnc_init(void)
{
    vmtx = xSemaphoreCreateMutex();
    txm = xSemaphoreCreateMutex();
    alw = heap_caps_malloc(ALLOWED * ENT, MALLOC_CAP_SPIRAM);
    alw_blob = heap_caps_malloc(1 + ALLOWED * ENT, MALLOC_CAP_SPIRAM);
    alw_reply = heap_caps_malloc(1 + ALLOWED * ENT, MALLOC_CAP_SPIRAM);
    apw_buf = heap_caps_malloc(ALLOWED * APW, MALLOC_CAP_SPIRAM);
    if (!alw || !alw_blob || !alw_reply) { free(alw); alw = NULL; ESP_LOGE(TAG, "no memory for the allowed devices"); }
    nvs_handle_t nh;
    if (nvs_open("cydvnc", NVS_READONLY, &nh) == ESP_OK) {
        size_t n = sizeof host;
        if (nvs_get_str(nh, "host", host, &n) != ESP_OK) host[0] = 0;
        if (nvs_get_u16(nh, "port", &port) != ESP_OK || !port) host[0] = 0;   /* no port: no last source */
        n = 0;
        saved = host[0] && nvs_get_str(nh, "pass", NULL, &n) == ESP_OK;
        n = 1 + ALLOWED * ENT;
        if (alw && nvs_get_blob(nh, "allowed", alw_blob, &n) == ESP_OK)
            for (size_t o = 1, i = 0; i < alw_blob[0] && nalw < ALLOWED && o < n; i++) {   /* VNC_ALLOWED_R's form */
                size_t k = alw_blob[o];
                if (k >= ENT || o + 1 + k > n) break;
                memcpy(alw[nalw], alw_blob + o + 1, k); alw[nalw++][k] = 0;
                o += 1 + k;
            }
        nvs_close(nh);
    }
    if (nvs_open("cydvnc", NVS_READWRITE, &nh) == ESP_OK) {   /* 1.2.2's saved passwords had no MAC: never usable now */
        if (nvs_erase_key(nh, "apass") == ESP_OK) { nvs_commit(nh); ESP_LOGI(TAG, "accept casts: passwords saved without a MAC dropped"); }
        nvs_close(nh);
    }
}
