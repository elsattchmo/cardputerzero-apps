/* p4sim: the P4 board's real cydproto code (main/cyd.c) on Linux. A pty stands in for the high-speed USB-C (the
 * CardputerZero's /dev/ttyACM0); the screen is a memory framebuffer. Prints the pty path on stdout, then:
 *   stdin "touch <id> <down> <x> <y>"   a finger, as touch.c reports it
 *   stdin "dump <file.ppm>"             writes the screen
 *   stdin "bl"                          prints the backlight level the host set
 *   stdin "chunk <n>"                   reads the pty at most n bytes at a time (packets split across reads)
 *   stdin "crc <init> <hex bytes>"      prints "crc <hex>": cydproto.h's cyd_crc16 (checked against binascii.crc_hqx)
 *   stdin "bulk <0|1>"                  the pty's bytes count as the USB bulk interface's (1) or the CDC's (0, default)
 *   stdin "txdelay <us>"                each packet sent takes that long (a slow link)
 *   stdin "tcp <hex bytes>"             feeds those bytes on the Wi-Fi link (its replies go nowhere); prints "tcp"
 *   stdin "linestate"                   the CDC's DTR/RTS changed (cydscreen's pulse_reset); prints "linestate"
 *   stdin "c6"                          prints "c6 <state>": RADIO_INFO's C6 state, without a packet (one wakes SLEEP);
 *                                       "c6 <state> held" while SLEEP holds Wi-Fi and BLE scans (the C6 stays up)
 *   stdin "sdcard <0|1>"                takes the fake microSD card out or puts it in (the next SD_GET finds out)
 *   stdin "sdfail"                      SD support failed to start (SD_GET / SD_MODE are NAKed); prints "sdfail"
 *   stdin "wifi <0..3>"                 the board's Wi-Fi for a cast: 0 joined (default), else CYD_VNC_W_WIFI_OFF /
 *                                       _WIFI_UNSET / _NOT_JOINED; prints "wifi <n>". VNC_SCAN answers (0 only) with two
 *                                       fake _rfb._tcp results after 200 ms
 *   stdin "sdslot <0|1>"                the slot fails to power on (1) or works again (0): SD_INFO ERROR until a retry
 *                                       (SD_GET at most every 5 s, or any SD_MODE, as sd.c); prints "sdslot <n>"
 *   stdin "peer <r> <m>"                an incoming cast's peer: r 0 on this network with MAC 02:00:00:00:00:m (default
 *                                       0 1), 1 the board's gateway (relayed), -1 no ARP entry; prints "peer <r> <m>"
 *   stdin "lport"                       prints "lport <n>": the port Accept casts listens on (any free one here), 0 if none
 *   stdin "font <0|1>"                  display_text draws font.h's glyphs (1; for screenshots) or plain boxes (0, default)
 * Used by apps/cydscreen/tests/test_p4_firmware.py to run cydscreen against the firmware itself. */
#define _GNU_SOURCE
#include "cyd.h"
#include "cydproto.h"
#include "display.h"
#include "power.h"
#include "vnc.h"
#include "esp_ota_ops.h"
#include "font.h"
#include "esp_timer.h"
#include <fcntl.h>
#include <stdint.h>
#include <poll.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define LW 800
#define LH 480
static uint16_t fb[LW * LH], canvas[LW * LH];   /* fb: the logical screen; canvas: the host's picture, as display.c */
static uint16_t *dst = fb;
static int dirty, dx0, dy0, dx1, dy1;
static int master = -1;
static uint8_t bl = POWER_BOOT_BL;
static int bulk;   /* "bulk 1": the pty stands in for the vendor bulk interface */
static int tx_delay_us;   /* "txdelay <us>": each packet sent takes this long (a slow link) */

/* ---- display.h, in memory (logical coordinates, no rotation). Pictures go through the canvas: the changed union,
 * clipped to the picture area, is copied onto fb at display_pic_flush, as display.c's PPA does at 1:1 ---- */
static void mark(int x, int y, int w, int h)
{
    if (dst != canvas || w <= 0 || h <= 0) return;
    if (!dirty) { dx0 = x; dy0 = y; dx1 = x + w; dy1 = y + h; dirty = 1; return; }
    if (x < dx0) dx0 = x;
    if (y < dy0) dy0 = y;
    if (x + w > dx1) dx1 = x + w;
    if (y + h > dy1) dy1 = y + h;
}
void display_size(int *w, int *h) { *w = LW; *h = LH; }
void display_fill(int x, int y, int w, int h, uint16_t c)
{
    for (int j = y; j < y + h && j < LH; j++) for (int i = x; i < x + w && i < LW; i++) if (i >= 0 && j >= 0) dst[j * LW + i] = c;
    mark(x, y, x + w > LW ? LW - x : w, y + h > LH ? LH - y : h);
}
void display_fill_fb(int x, int y, int w, int h, uint16_t c)   /* never dst: that follows pic_begin/end under mtx */
{ for (int j = y; j < y + h && j < LH; j++) for (int i = x; i < x + w && i < LW; i++) if (i >= 0 && j >= 0) fb[j * LW + i] = c; }
void display_blit(const panel_blit *b, const uint16_t *px)
{
    if (b->x >= LW || b->y >= LH) return;
    int scale = b->scale ? b->scale : 1;
    int w = b->w * scale, h = b->h * scale;
    if (w > LW - b->x) w = LW - b->x;
    if (h > LH - b->y) h = LH - b->y;
    for (int y = 0; y < h; ++y)
        for (int x = 0; x < w; ++x)
            dst[(b->y + y) * LW + b->x + x] = px[(y / scale) * b->w + x / scale];
    mark(b->x, b->y, w, h);
}
void display_present(void) {}
void display_view(int vw, int vh, int zoom, int area_h)   /* sim: always 1:1; the area black, as display.c */
{ (void)vw; (void)vh; (void)zoom; display_fill(0, 0, LW, area_h, 0); dirty = 0; }
int display_view_on(void) { return 0; }
int display_pic_begin(void) { dst = canvas; return 1; }
int display_pic_end(void) { dst = fb; return 0; } /* simulated JPEG validates headers only */
void display_pic_copy(uint16_t *out, const display_pic *p)
{
    for (int row = 0; row < p->h; ++row)
        memcpy(out + row*p->w, canvas + (row+p->y)*LW+p->x, 2*p->w);
}
int display_pic_take(int area_h, display_pic *p, int *y0, int *y1)
{
    if (!dirty) return 0;
    dirty = 0;
    if (dy1 > area_h) dy1 = area_h;
    if (dy0 >= dy1) return 0;
    *p = (display_pic){ dx0, dy0, dx1 - dx0, dy1 - dy0, dx0, dy0, 1, 1 };
    *y0 = dy0; *y1 = dy1;
    return 1;
}
static pthread_mutex_t fb_lock = PTHREAD_RECURSIVE_MUTEX_INITIALIZER_NP;
void display_lock(void) { pthread_mutex_lock(&fb_lock); }
void display_unlock(void) { pthread_mutex_unlock(&fb_lock); }
void display_put_from(const uint16_t *src, int sw, int sh, const display_pic *p)   /* as the PPA: nearest pixel */
{
    int ow = (int)(p->w * p->sx), oh = (int)(p->h * p->sy);
    if (p->x < 0 || p->y < 0 || p->x + p->w > sw || p->y + p->h > sh || p->ox < 0 || p->oy < 0 || p->ox + ow > LW || p->oy + oh > LH) {
        fprintf(stderr, "PPA refused: block %d,%d %dx%d of %dx%d -> %dx%d at %d,%d\n", p->x, p->y, p->w, p->h, sw, sh, ow, oh, p->ox, p->oy);
        return;   /* the driver's ESP_ERR_INVALID_ARG: nothing written */
    }
    display_lock();
    for (int j = 0; j < oh; j++)
        for (int i = 0; i < ow; i++)
            fb[(p->oy + j) * LW + p->ox + i] = src[(size_t)(p->y + (int)(j / p->sy)) * sw + p->x + (int)(i / p->sx)];
    display_unlock();
}
void display_pic_put(const display_pic *p) { display_put_from(canvas, LW, LH, p); }
static int real_font;   /* "font 1": font.h's glyphs, as display.c draws them */
static int glyph(int c) { return c < FONT_FIRST || c > FONT_LAST ? '?' - FONT_FIRST : c - FONT_FIRST; }
int display_text_width(const char *s)
{
    if (!real_font) return 12 * (int)strlen(s);
    int w = 0;
    for (; *s; s++) w += font_glyph[glyph((unsigned char)*s)].w;
    return w;
}
int display_text(int x, int y, const char *s, uint16_t fg, uint16_t bg)   /* fb, as display.c's put() */
{
    if (!real_font) { display_fill_fb(x, y, display_text_width(s), 29, bg); return x + display_text_width(s); }
    for (; *s; s++) {
        int g = glyph((unsigned char)*s), w = font_glyph[g].w;
        const uint8_t *d = font_data + font_glyph[g].off;
        for (int i = 0; i < w * FONT_H; i++) {
            unsigned a = (i & 1) ? d[i >> 1] & 15 : d[i >> 1] >> 4;
            int px = x + i % w, py = y + i / w;
            uint16_t c = bg;
            if (a) {
                unsigned r = (((bg >> 11) & 31) * (15 - a) + ((fg >> 11) & 31) * a) / 15;
                unsigned gg = (((bg >> 5) & 63) * (15 - a) + ((fg >> 5) & 63) * a) / 15;
                unsigned b = ((bg & 31) * (15 - a) + (fg & 31) * a) / 15;
                c = (uint16_t)(r << 11 | gg << 5 | b);
            }
            if (px >= 0 && px < LW && py >= 0 && py < LH) fb[py * LW + px] = c;
        }
        x += w;
    }
    return x;
}
void display_triangle(int x0, int y0, int x1, int y1, int x2, int y2, uint16_t c) { (void)x1; (void)y1; (void)x2; (void)y2; display_fill(x0 - 2, y0 - 2, 4, 4, c); }
esp_err_t display_jpeg_at(int x, int y, const uint8_t *jpg, size_t n, int max_y) { (void)x; (void)y; (void)max_y; return n > 4 && jpg[0] == 0xFF && jpg[1] == 0xD8 ? ESP_OK : ESP_FAIL; }
/* the hardware decoder's stand-in for data starting FF D8, with display.c's SOF handling (display_jpeg_fit) and
 * esp_driver_jpeg's rules (IDF 5.5.4): its SOF's width x height a multiple of 8, 3 components sampled 0x11 (4:4:4),
 * 0x21 (4:2:2) or 0x22 (4:2:0) (gray and others refused: RGB565 output), output padded to Y's sampling x 8 from the SOF's
 * size. The picture is magenta on even rows and cyan on odd ones, the padding green; then display.c's row copy */
static esp_err_t sim_jpeg_decode(uint8_t *jpg, size_t n, uint16_t *dst, int stride, int w, int h)
{
    if (n < 4 || jpg[0] != 0xFF || jpg[1] != 0xD8 || w <= 0 || h <= 0) return ESP_FAIL;
    int o = display_jpeg_sof(jpg, n);
    if (display_jpeg_fit(jpg, o, w, h)) return ESP_ERR_INVALID_ARG;
    int jh = jpg[o + 5] << 8 | jpg[o + 6], jw = jpg[o + 7] << 8 | jpg[o + 8], hv = jpg[o + 11];
    if ((jw * jh) % 8) return ESP_ERR_INVALID_STATE;   /* jpeg_parse_sof_marker */
    if (jpg[o + 9] != 3 || (hv != 0x11 && hv != 0x21 && hv != 0x22)) return ESP_ERR_INVALID_STATE;
    int mx = (hv >> 4) * 8, my = (hv & 15) * 8;
    int sw = (jw + mx - 1) / mx * mx, sh = (jh + my - 1) / my * my;
    uint16_t *out = malloc((size_t)sw * sh * 2);
    if (!out) return ESP_ERR_NO_MEM;
    for (int y = 0; y < sh; y++)
        for (int x = 0; x < sw; x++) out[(size_t)y * sw + x] = x >= w || y >= h ? 0x07E0 : y & 1 ? 0x07FF : 0xF81F;
    int r = display_jpeg_rows(dst, stride, out, (uint32_t)sw * sh * 2, mx, my, w, h, h);
    free(out);
    return r ? ESP_ERR_INVALID_SIZE : ESP_OK;
}
esp_err_t display_jpeg_decode(uint8_t *jpg, size_t n, uint16_t *dst, int stride, int w, int h, int quiet)
{
    esp_err_t e = sim_jpeg_decode(jpg, n, dst, stride, w, h);
    if (e != ESP_OK && !quiet) fprintf(stderr, "W display: cast JPEG refused: rect %dx%d\n", w, h);   /* as display.c */
    return e;
}
void display_jpeg_trim(void) {}

/* ---- power.h ---- */
void power_backlight(uint8_t level) { bl = level; }
uint8_t power_backlight_level(void) { return bl; }
void power_link_tick(int linked) { (void)linked; }

/* ---- transports and Wi-Fi ---- */
int usb_cdc_send(const uint8_t *p, size_t n, int bulk_if)
{ (void)bulk_if; if (tx_delay_us) usleep((useconds_t)tx_delay_us); while (n) { ssize_t w = write(master, p, n); if (w <= 0) { if (w < 0) usleep(1000); continue; } p += w; n -= (size_t)w; } return 0; }
#ifdef CONFIG_P4_GROVE_UART
#define SIM_LINK CYD_L_UART
void grove_uart_reply(const uint8_t *p, size_t n) { usb_cdc_send(p, n, 0); }
void grove_uart_speed(uint32_t baud) { (void)baud; }
#else
#define SIM_LINK CYD_L_USB
#endif
#ifdef CONFIG_P4_JP1_INPUTS
int jp1_ready(void) { return 1; }
uint64_t jp1_levels(void) { return UINT64_C(1) << 52; }
#endif
int wifi_tcp_send(const uint8_t *p, size_t n) { (void)p; (void)n; return -1; }
int wifi_cyd_set(const uint8_t *p, uint16_t len) { (void)p; return len >= 1 + 1 + 16 ? 0 : 3; }
uint16_t wifi_cyd_info(uint8_t *a) { memset(a, 0, 8); return 8; }
int wifi_cyd_scan(int link, uint16_t ms) { (void)ms; uint8_t a[3] = { 1, 0, 1 }; cyd_send_unasked(link, 0x87, a, 3); return 0; }
/* the VNC viewer's Wi-Fi (wifi.c on the board): "wifi <n>", and a fake mDNS browse */
static volatile int wifi_why, vscan_on;
int wifi_cyd_vnc_why(void) { return wifi_why; }
void wifi_cyd_fast(int on) { fprintf(stderr, "wifi: power save %s\n", on ? "off" : "back"); }
static void *fake_vnc_scan(void *a)
{
    int l = (int)(intptr_t)a;
    usleep(200000);
    static const uint8_t ip1[4] = { 192, 168, 1, 20 }, ip2[4] = { 192, 168, 1, 31 };
    char longname[71]; memset(longname, 'A', 70); longname[70] = 0;   /* cut to 63 */
    uint8_t r[140], d[2] = { 2, 0 };
    cyd_send_unasked(l, CYD_VNC_RESULT, r, vnc_result_pack(r, ip1, 5900, "Office PC", "office-pc"));
    cyd_send_unasked(l, CYD_VNC_RESULT, r, vnc_result_pack(r, ip2, 5901, longname, "android-1.local"));
    cyd_send_unasked(l, CYD_VNC_DONE, d, 2);
    vscan_on = 0;
    return NULL;
}
int wifi_cyd_vnc_scan(int link, uint16_t ms)
{
    (void)ms;
    if (wifi_why || __atomic_exchange_n(&vscan_on, 1, __ATOMIC_SEQ_CST)) return CYD_E_RANGE;
    pthread_t t;
    pthread_create(&t, NULL, fake_vnc_scan, (void *)(intptr_t)link);
    pthread_detach(t);
    return 0;
}
/* an incoming peer as wifi.c finds it: "peer <r> <m>": r 0 its ARP entry (MAC 02:00:00:00:00:m), 1 the gateway, -1 none */
static volatile int peer_r, peer_m = 1;
int wifi_cyd_peer(uint32_t ip, uint8_t mac[6])
{
    (void)ip;
    if (peer_r) return peer_r;
    static const uint8_t base[6] = { 2, 0, 0, 0, 0, 0 };
    memcpy(mac, base, 6); mac[5] = (uint8_t)peer_m;
    return 0;
}
/* the radio switches (c6ota.c on the board): kept in memory; the C6 "ready" when a switch is on, else off: idle with
 * its version (it started at boot here; on the board, held in reset with none until it first starts) */
static uint8_t radio_w = 1, radio_b = 1;
static volatile int radio_paused;   /* SLEEP: Wi-Fi stopped and BLE scans off, the C6 up, the switches kept */
static void fake_scan_stop(void);
void radio_pause(void) { radio_paused = 1; fake_scan_stop(); blescan_end(); }   /* as ble_cyd_scan_stop */
void radio_resume(void) { radio_paused = 0; }
void radio_set(int w, int b)
{
    radio_w = (uint8_t)w; radio_b = (uint8_t)b;
    if (!b) { fake_scan_stop(); blescan_end(); }   /* as ble_cyd_radio(0): a running scan answers with what it found */
}
uint16_t radio_info(uint8_t *a)
{
    a[0] = radio_w; a[1] = radio_b; a[2] = radio_w || radio_b ? CYD_C6_READY : CYD_C6_OFF;
    memcpy(a + 3, "2.13.1", 6);
    return 9;
}

/* ---- Bluetooth (ble.c on the board): a fake scan through the real blescan.c. 250 advertisers, each heard four
 * times: weak and nameless; (after a 0.6 s pause, for "Bluetooth off mid-scan") strong with a name and (even ones)
 * Apple's company id; weak with a new name; without an RSSI (127), with an empty name and a truncated manufacturer
 * AD. Before them all one advertiser heard only without an RSSI. Expected: 200 results (the cap), each at -50 dBm
 * named "new N"; Bluetooth off in the pause: the 200 nameless ones at -80 ---- */
static pthread_t scan_thread;
static volatile int scan_on, scan_stop;
static int fake_pause(int ms) { for (; ms > 0 && !scan_stop; ms -= 10) usleep(10000); return scan_stop; }
static void *fake_scan(void *a)
{
    (void)a;
    if (fake_pause(300)) return NULL;   /* long enough for a second BLE_SCAN to find it running */
    static const uint8_t noise[6] = { 0xC0, 0xFF, 0xEE, 0x01, 0, 0 };
    blescan_seen(noise, 1, 127, NULL, 0);
    for (int pass = 0; pass < 4; pass++) {
        if (pass == 1 && fake_pause(600)) return NULL;   /* Bluetooth off: radio_set answers with what was found */
        for (int i = 0; i < 250; i++) {
            uint8_t mac[6] = { 0xC0, 0xFF, 0xEE, 0x00, (uint8_t)(i >> 8), (uint8_t)i }, ad[40]; int n = 0;
            if (pass == 1 || pass == 2) {
                char name[16]; int nl = snprintf(name, sizeof name, pass == 1 ? "dev %d" : "new %d", i);
                ad[n++] = (uint8_t)(nl + 1); ad[n++] = pass == 1 ? 0x08 : 0x09; memcpy(ad + n, name, (size_t)nl); n += nl;
                if (pass == 1 && !(i & 1)) { ad[n++] = 5; ad[n++] = 0xFF; ad[n++] = 0x4C; ad[n++] = 0x00; ad[n++] = 2; ad[n++] = 0x15; }
            } else if (pass == 3) {   /* an empty name, then a manufacturer AD cut off after its first byte */
                ad[n++] = 1; ad[n++] = 0x09; ad[n++] = 7; ad[n++] = 0xFF; ad[n++] = 0x01;
            }
            blescan_seen(mac, 1, pass == 1 ? -50 : pass == 3 ? 127 : -80, ad, (uint8_t)n);
        }
    }
    blescan_end();
    return NULL;
}
static void fake_scan_stop(void)   /* as nimble_port_stop: the scan's task is gone before the results go out */
{
    if (!scan_on) return;
    scan_stop = 1;
    pthread_join(scan_thread, NULL);
    scan_on = scan_stop = 0;
}
int ble_cyd_scan(int link, uint16_t seconds)
{
    (void)seconds;
    if (!radio_b || blescan_begin(link)) return CYD_E_RANGE;
    fake_scan_stop();   /* the previous one's thread, done by now */
    scan_on = 1;
    pthread_create(&scan_thread, NULL, fake_scan, NULL);
    return 0;
}
int ble_cyd_caps(void) { return 1; }

/* ---- the microSD card (sd.c on the board): a fake 8 GB FAT32 card, 4 GB free; a mode change applies at once ---- */
static int sd_in = 1, sd_st = CYD_SD_NONE, sd_m, sd_l = -1, slot_bad, slot_failed;
static int64_t slot_at = -10000000;
static uint16_t fake_sd_info(uint8_t *a)
{
    int card = sd_st == CYD_SD_MOUNTED || sd_st == CYD_SD_SHARED;
    uint64_t size = card ? 8ull << 30 : 0, fr = sd_st == CYD_SD_MOUNTED ? 4ull << 30 : 0;
    a[0] = (uint8_t)sd_st; a[1] = card ? CYD_FS_FAT32 : CYD_FS_NONE;
    memcpy(a + 2, &size, 8); memcpy(a + 10, &fr, 8);
    return 18;
}
static void sd_update(void)   /* as sd_task: the new state, unasked if it changed */
{
    int st = sd_m == CYD_SD_MODE_OFF ? CYD_SD_OFF : slot_failed ? CYD_SD_ERROR : !sd_in ? CYD_SD_NONE
           : sd_m == CYD_SD_MODE_CP0 ? CYD_SD_SHARED : CYD_SD_MOUNTED;
    if (st == sd_st) return;
    sd_st = st;
    uint8_t a[64];
    if (sd_l >= 0) cyd_send_unasked(sd_l, CYD_SD_INFO, a, fake_sd_info(a));
}
uint16_t sd_info(uint8_t *a) { return fake_sd_info(a); }
static void slot_try(void) { slot_at = esp_timer_get_time(); slot_failed = slot_bad; }   /* sd.c's power_on */
void sd_get(int l) { sd_l = l; if (slot_failed && esp_timer_get_time() - slot_at >= 5000000) slot_try(); sd_update(); }
void sd_mode(int l, int m) { sd_l = l; sd_m = m; if (m != CYD_SD_MODE_OFF) slot_try(); sd_update(); }
static int sd_ok = 1;   /* "sdfail": SD support failed to start */
int sd_caps(void) { return sd_ok; }

/* ---- OTA, into memory ---- */
static esp_partition_t part = { 6 << 20, "ota_1" }, running = { 6 << 20, "ota_0" };
static esp_ota_img_states_t run_state = ESP_OTA_IMG_PENDING_VERIFY;   /* as just after an OTA: the first link marks it valid */
const esp_partition_t *esp_ota_get_running_partition(void) { return &running; }
const esp_partition_t *esp_ota_get_last_invalid_partition(void) { return NULL; }
esp_err_t esp_ota_get_state_partition(const esp_partition_t *p, esp_ota_img_states_t *s) { *s = p == &running ? run_state : ESP_OTA_IMG_NEW; return 0; }
esp_err_t esp_ota_mark_app_valid_cancel_rollback(void) { run_state = ESP_OTA_IMG_VALID; return 0; }
const esp_partition_t *esp_ota_get_next_update_partition(const esp_partition_t *p) { (void)p; return &part; }
esp_err_t esp_ota_begin(const esp_partition_t *p, size_t size, esp_ota_handle_t *h) { (void)p; (void)size; *h = 1; return 0; }
esp_err_t esp_ota_write(esp_ota_handle_t h, const void *d, size_t n) { (void)h; (void)d; (void)n; return 0; }
esp_err_t esp_ota_end(esp_ota_handle_t h) { (void)h; fprintf(stderr, "OTA image complete\n"); return 0; }
esp_err_t esp_ota_abort(esp_ota_handle_t h) { (void)h; return 0; }
esp_err_t esp_ota_set_boot_partition(const esp_partition_t *p) { (void)p; return 0; }

static void *ticker(void *a) { (void)a; for (;;) { usleep(100000); cyd_tick(); } return NULL; }

int main(void)
{
    master = posix_openpt(O_RDWR | O_NOCTTY);
    grantpt(master); unlockpt(master);
    setvbuf(stdout, NULL, _IOLBF, 0);
    setvbuf(stdin, NULL, _IONBF, 0);   /* poll() sees every command line: nothing waits in a stdio buffer */
    cyd_init();
    sd_st = CYD_SD_MOUNTED;   /* the boot probe */
    cyd_link_up(SIM_LINK);
    printf("%s\n", ptsname(master));
    pthread_t t; pthread_create(&t, NULL, ticker, NULL);
    static uint8_t buf[65536];
    char line[256];
    size_t chunk = sizeof buf;
    for (;;) {
        struct pollfd pf[2] = { { master, POLLIN, 0 }, { 0, POLLIN, 0 } };
        if (poll(pf, 2, 50) <= 0) continue;
        if (pf[0].revents & POLLIN) { ssize_t r = read(master, buf, chunk); if (r > 0) cyd_rx(SIM_LINK, bulk, buf, (size_t)r); }
        if (pf[1].revents & POLLIN) {
            if (!fgets(line, sizeof line, stdin)) return 0;
            int id, down, x, y, n; unsigned v0; char path[200];
            if (sscanf(line, "touch %d %d %d %d", &id, &down, &x, &y) == 4) cyd_touch((uint8_t)id, down, x, y);
            else if (sscanf(line, "dump %199s", path) == 1) {
                cyd_flush();   /* the picture so far, now: this thread feeds cyd_rx, so nothing new comes in while fb is read */
                FILE *f = fopen(path, "wb");
                fprintf(f, "P6\n%d %d\n255\n", LW, LH);
                for (int i = 0; i < LW * LH; i++) {
                    uint16_t v = fb[i];
                    uint8_t c[3] = { (uint8_t)(((v >> 11) & 31) * 255 / 31), (uint8_t)(((v >> 5) & 63) * 255 / 63), (uint8_t)((v & 31) * 255 / 31) };
                    fwrite(c, 1, 3, f);
                }
                fclose(f);
                printf("dumped\n");
            } else if (!strncmp(line, "bl", 2)) printf("bl %u\n", bl);
            else if (!strncmp(line, "linestate", 9)) { cyd_usb_line_state(); printf("linestate\n"); }
            else if (!strncmp(line, "c6", 2)) { uint8_t a[16]; radio_info(a); printf("c6 %u%s\n", a[2], radio_paused ? " held" : ""); }
            else if (sscanf(line, "peer %d %d", &n, &x) == 2) { peer_r = n; peer_m = x; printf("peer %d %d\n", n, x); }
            else if (sscanf(line, "wifi %d", &n) == 1) { wifi_why = n; printf("wifi %d\n", n); }
            else if (!strncmp(line, "lport", 5)) printf("lport %d\n", vnc_listen_port());
            else if (sscanf(line, "font %d", &n) == 1) { real_font = n != 0; printf("font %d\n", real_font); }
            else if (sscanf(line, "sdslot %d", &n) == 1) { slot_bad = n != 0; printf("sdslot %d\n", slot_bad); }
            else if (!strncmp(line, "sdfail", 6)) { sd_ok = 0; printf("sdfail\n"); }
            else if (sscanf(line, "sdcard %d", &n) == 1) { sd_in = n != 0; printf("sdcard %d\n", sd_in); }
            else if (sscanf(line, "txdelay %d", &n) == 1) { tx_delay_us = n; printf("txdelay %d\n", n); }
            else if (sscanf(line, "bulk %d", &n) == 1) { bulk = n != 0; printf("bulk %d\n", bulk); }
            else if (sscanf(line, "chunk %d", &n) == 1 && n > 0 && (size_t)n <= sizeof buf) { chunk = (size_t)n; printf("chunk %d\n", n); }
            else if (!strncmp(line, "tcp ", 4)) {
                uint8_t d[120]; size_t k = 0; unsigned v;
                for (const char *c = line + 4; k < sizeof d && sscanf(c, "%2x", &v) == 1; c += 2) d[k++] = (uint8_t)v;
                cyd_rx(CYD_L_TCP, 0, d, k);
                printf("tcp\n");
            }
            else if (sscanf(line, "crc %x %n", &v0, &n) == 1) {
                uint8_t d[128]; size_t k = 0; unsigned v;
                for (const char *c = line + n; k < sizeof d && sscanf(c, "%2x", &v) == 1; c += 2) d[k++] = (uint8_t)v;
                printf("crc %04x\n", cyd_crc16((uint16_t)v0, d, k));
            }
        }
    }
}

/* logbuf (main/logbuf.c is ESP-IDF only): a fixed log for LOG_FETCH */
size_t logbuf_read(uint32_t from, uint8_t *out, size_t max, uint32_t *start, uint32_t *end)
{
    static const char t[] = "I (1) p4sim: log\n";
    uint32_t total = sizeof t - 1;
    if (from > total) from = total;
    size_t n = total - from < max ? total - from : max;
    memcpy(out, t + from, n);
    *start = from; *end = total;
    return n;
}
