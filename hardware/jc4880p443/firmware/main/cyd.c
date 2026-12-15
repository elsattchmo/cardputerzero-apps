#include "cyd.h"
#ifdef CONFIG_P4_JP1_INPUTS
#include "jp1.h"
#endif
#include "logbuf.h"
#include "cydproto.h"
#include "board.h"
#include "display.h"
#include "pace.h"
#include "power.h"
#include "vnc.h"
#include <string.h>
#include <stdlib.h>
#include "esp_heap_caps.h"
#include "esp_log.h"
#include "esp_ota_ops.h"
#include "esp_system.h"
#include "esp_attr.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "freertos/task.h"
#include "miniz.h"
#include "esp_rom_md5.h"

static const char *TAG = "cyd";
#ifdef CONFIG_P4_GROVE_CN2
#define AUX_LINK_NAME "CN2"
#else
#define AUX_LINK_NAME "JP1"
#endif

#define BAR_H 50              /* the key bar: 6 keys, finger-sized on 800 px */
#define NKEYS 6
#define STATUS_H (FONT_HEIGHT + 4)
#define FONT_HEIGHT 29        /* font.h's FONT_H (not included here: it holds the glyph data) */
#define LINK_IDLE_MS 3000     /* the host PINGs every second: 3 s of silence is a lost link (the CYD's TCP idle) */
#define TOUCH_MOVE_MS 30      /* TOUCH moves at most this often, as the CYD */
#define FRAME_MS 16           /* the picture goes on the panel at most this often (60 Hz)... */
#define QUIET_MS 2            /* ...and as soon as the link has been quiet this long */
#define C_BG 0x0000
#define C_BAR 0x18E3
#define C_KEY 0x31A6
#define C_KEY_DOWN 0x055D
#define C_FG 0xE73C
#define C_DIM 0x8C51

static const uint8_t key_ids[NKEYS] = { CYD_K_ESC, CYD_K_LEFT, CYD_K_UP, CYD_K_DOWN, CYD_K_RIGHT, CYD_K_ENTER };

static SemaphoreHandle_t mtx, txmtx;
static TaskHandle_t flush_tsk;
enum { FLUSH_BAND = 1, FLUSH_FRAME = 2 };
static cyd_parser parser[CYD_LINKS];
static int linked[CYD_LINKS], active = -1, ever_linked;
static int64_t last_rx[CYD_LINKS];
static volatile int parser_reset[CYD_LINKS];   /* cyd_link_up asked for a fresh parser */
static uint8_t tx_seq, *txbuf;
static uint16_t *pix;
static int W, H, bar_on = 1, bar_y, touch_mode, pressed = -1, wake_touch;
static uint32_t pkt_ok[CYD_LINKS], pkt_bad[CYD_LINKS];
static char status_text[61];
static int64_t touch_sent_at;
static int waiting_drawn;
static int64_t last_host_ms;
static int bulk_nocrc;   /* the last USB HELLO came over bulk with CYD_HELLO_NO_CRC: that session goes without CRC */
static int rx_bulk;      /* the USB bytes being parsed (or, between calls, the last ones) came over bulk: under mtx */
static volatile int usb_fresh;   /* a new USB session (mount): CRC and the CDC again, applied under mtx */
/* SLEEP: backlight off, Wi-Fi stopped and BLE scans off (radio_pause), nothing drawn; the USB link stays up (no deep sleep with USB
 * device mode). Any packet, a CDC line-state change (the host's pulse_reset) or, with CYD_WAKE_TOUCH, a touch wakes it.
 * With CYD_WAKE_KEEP_WIFI the radios and the Accept-casts listener stay up, and a cast coming in wakes it (and the host) */
static int asleep, sleep_link, sleep_flags;   /* under mtx */
static uint32_t sleep_gen;                     /* under mtx: vnc_shown_gen at the sleep: a cast with another number wakes it
                                                * (the one SLEEP stopped, still ending, doesn't; one coming in just after
                                                * it does, even if no tick saw the board idle in between) */
static uint8_t sleep_bl;                       /* the backlight level before it slept */
static volatile int wake_req;                  /* the CDC's line state changed while asleep: cyd_tick wakes it */

static void usb_session_check(void)   /* under mtx */
{
    if (usb_fresh) { usb_fresh = 0; bulk_nocrc = rx_bulk = 0; }
}

/* OTA */
static const esp_partition_t *ota_part;
static esp_ota_handle_t ota_h;
static uint32_t ota_size, ota_done;
static char ota_md5[33];
static md5_context_t ota_md5_ctx;

static int64_t now_ms(void) { return esp_timer_get_time() / 1000; }

/* App rollback (CONFIG_BOOTLOADER_APP_ROLLBACK_ENABLE; the bootloader with it is flashed once over the serial port): a new
 * firmware boots pending verify and marks itself valid at its first HELLO answered (USB, bulk or TCP), or an OTA_BEGIN.
 * A reset before that (a crash, a watchdog, a brownout) and the bootloader boots the previous slot. The first link, not a
 * timer: it proves what a remote recovery needs (cydscreen reaches the board, so it can send the next OTA); a firmware
 * whose USB enumerates but whose cydproto is broken would outlast a 60 s timer and strand the board */
static int app_pending;

static void app_boot_check(void)
{
    const esp_partition_t *run = esp_ota_get_running_partition(), *bad = esp_ota_get_last_invalid_partition();
    esp_ota_img_states_t s;
    app_pending = run && esp_ota_get_state_partition(run, &s) == ESP_OK && s == ESP_OTA_IMG_PENDING_VERIFY;
    if (app_pending) ESP_LOGW(TAG, "new firmware pending verify (%s): valid at the first link, else rolled back", run->label);
    else if (bad) ESP_LOGW(TAG, "rolled back from %s (that firmware never linked)", bad->label);
}

static void app_valid(void)   /* under mtx: once a host spoke cydproto with this firmware */
{
    if (!app_pending) return;
    app_pending = 0;
    esp_err_t e = esp_ota_mark_app_valid_cancel_rollback();
    if (e == ESP_OK) ESP_LOGI(TAG, "firmware " CYD_FW_VERSION " marked valid");
    else ESP_LOGE(TAG, "firmware not marked valid: %s", esp_err_to_name(e));
}

/* no CRC on this link now: the USB bulk session that asked for it (USB has its own CRC); never the CDC or Wi-Fi */
static int no_crc(int link) { return link == CYD_L_USB && bulk_nocrc && rx_bulk; }

/* ---- sending ---- */
static void send_raw(int link, const uint8_t *p, size_t n)
{
#ifdef CONFIG_P4_GROVE_UART
    if (link == CYD_L_UART) { grove_uart_reply(p, n); return; }
#endif
#ifdef CONFIG_P4_SPI_VIDEO
    if (link == CYD_L_SPI) { spi_video_reply(p, n); return; }
#endif
    if (link == CYD_L_USB) usb_cdc_send(p, n, rx_bulk); else wifi_tcp_send(p, n);   /* back on the USB interface that spoke */
}

static void send(int link, uint8_t type, int seq, const uint8_t *p, uint16_t len)   /* seq -1: the next unasked one */
{
    if (link < 0) return;
    xSemaphoreTake(txmtx, portMAX_DELAY);   /* also tx_seq: other tasks (NimBLE's, the C6's) send unasked packets */
    if (seq < 0) seq = tx_seq++;
    size_t n = cyd_pack_crc(txbuf, type, (uint8_t)seq, p, len, !no_crc(link));
    send_raw(link, txbuf, n);
    xSemaphoreGive(txmtx);
}

void cyd_send_unasked(int link, uint8_t type, const uint8_t *p, uint16_t len) { send(link, type, -1, p, len); }
static void ack(int l, uint8_t seq) { send(l, CYD_ACK, seq, NULL, 0); }
static void nak(int l, uint8_t seq, uint8_t why) { send(l, CYD_NAK, seq, &why, 1); }

/* ---- the firmware's own drawing: key bar, status line, waiting screen ---- */
static void draw_key(int i, int down)
{
    int kw = W / NKEYS, x = i * kw, y = bar_y, cx = x + kw / 2, cy = y + BAR_H / 2;
    uint16_t bg = down ? C_KEY_DOWN : C_KEY;
    display_fill(x, y, kw, BAR_H, C_BAR);
    display_fill(x + 3, y + 4, kw - 6, BAR_H - 8, bg);
    const char *label = key_ids[i] == CYD_K_ESC ? "Esc" : key_ids[i] == CYD_K_ENTER ? "OK" : NULL;
    if (label) { display_text(cx - display_text_width(label) / 2, cy - FONT_HEIGHT / 2, label, C_FG, bg); return; }
    int a = 12;
    switch (key_ids[i]) {
    case CYD_K_LEFT:  display_triangle(cx - a, cy, cx + a, cy - a, cx + a, cy + a, C_FG); break;
    case CYD_K_RIGHT: display_triangle(cx + a, cy, cx - a, cy - a, cx - a, cy + a, C_FG); break;
    case CYD_K_UP:    display_triangle(cx, cy - a, cx - a, cy + a, cx + a, cy + a, C_FG); break;
    case CYD_K_DOWN:  display_triangle(cx, cy + a, cx - a, cy - a, cx + a, cy - a, C_FG); break;
    }
}

/* While a cast is busy the board's screen is the cast's: the key bar, the status line and the waiting screen draw nothing */
static void draw_bar(void)
{
    if (!bar_on || vnc_busy()) return;
    for (int i = 0; i < NKEYS; i++) draw_key(i, i == pressed);
}

static void draw_status_at(int by, const char *t)   /* by: the key bar's top */
{
    if (vnc_busy()) return;
    int y = by - STATUS_H;   /* over the bottom of the picture, as the CYD's status line */
    display_lock();          /* the line lands whole */
    display_fill_fb(0, y, W, STATUS_H, C_BG);   /* never the canvas: flush_task draws this without mtx, mid-picture */
    if (t[0]) display_text(8, y + 2, t, C_DIM, C_BG);
    display_unlock();
}

static void draw_status(void) { draw_status_at(bar_y, status_text); }

/* The host's picture on the panel: what changed since the last take, never over the key bar; the status line (as it
 * was at the take: by, st) stays on top. Under the fb lock only, so the canvas keeps taking pictures meanwhile. */
static void put_picture(const display_pic *p, int y1, int by, const char *st)
{
    display_lock();
    display_pic_put(p);
    if (st[0] && y1 > by - STATUS_H) draw_status_at(by, st);
    display_present();
    /* Measure completed canvas updates, independent of sender FPS and LCD scanout.
     * Both callers hold the framebuffer lock. Exclude idle gaps between clips. */
    static int64_t previous;
    static unsigned count, elapsed, slow, peak;
    int64_t now = now_ms(), gap = now - previous;
    if (!previous || gap > 1500) {
        count = elapsed = slow = peak = 0;
    } else {
        elapsed += (unsigned)gap;
        if (gap > 33) ++slow;
        if ((unsigned)gap > peak) peak = (unsigned)gap;
        if (++count == 200) {
            ESP_LOGI(TAG, "pacing 200 in %u ms, over33=%u max=%u ms", elapsed, slow, peak);
            count = elapsed = slow = peak = 0;
        }
    }
    previous = now;
    display_unlock();
}

/* The RX task owns mode changes under mtx. Only fb_lock is needed by
 * the presentation clock, so a slow decode or TCP reply cannot hold it. */
static TaskHandle_t presenter;
static pace_clock clock30;
static struct { uint16_t *pixels; display_pic pic; int64_t arrived; } slots[PACE_SLOTS];
static int buffered;
static unsigned frames30, max_gap, gaps50, delay_sum, delay_max;
static int64_t previous30, first30;

static void report30(void)
{
    if (frames30 > 1)
        ESP_LOGI(TAG, "buffer n=%u span=%u max=%u over50=%u delay=%u peak=%u drop=%u",
                 frames30, (unsigned)((previous30-first30)/1000), max_gap, gaps50,
                 delay_sum/frames30, delay_max, clock30.drops);
    frames30 = max_gap = gaps50 = delay_sum = delay_max = clock30.drops = 0;
}

static void buffer_mode(int enable)
{
    if (enable == buffered) return;
    display_lock();
    if (enable && presenter) {
        buffered = 1;
        for (int i = 0; i < PACE_SLOTS; ++i) {
            slots[i].pixels = heap_caps_malloc(800*480*2, MALLOC_CAP_SPIRAM);
            if (!slots[i].pixels) {
                ESP_LOGW(TAG, "video buffer unavailable, presenting immediately");
                buffered = 0;
                break;
            }
        }
    } else buffered = 0;
    if (!buffered) {
        report30();
        for (int i = 0; i < PACE_SLOTS; ++i) {
            free(slots[i].pixels);
            slots[i].pixels = NULL;
        }
        clock30 = (pace_clock){0};
        previous30 = 0;
    }
    display_unlock();
}

static void queue_picture(void)
{
    display_pic p;
    int y0, y1;
    if (!display_pic_take(bar_y, &p, &y0, &y1)) return;
    int64_t us = esp_timer_get_time();
    display_lock();
    unsigned i = pace_push(&clock30, us);
    display_pic_copy(slots[i].pixels, &p);
    p.x = p.y = 0;
    slots[i].pic = p;
    slots[i].arrived = us;
    display_unlock();
    xTaskNotifyGive(presenter);
}

static void present30(void *arg)
{
    (void)arg;
    for (;;) {
        uint32_t wait = portMAX_DELAY;
        display_lock();
        int i = pace_pop(&clock30, esp_timer_get_time());
        if (i >= 0) {
            display_pic *p = &slots[i].pic;
            display_put_from(slots[i].pixels, p->w, p->h, p);
            display_present();
            int64_t us = esp_timer_get_time();
            unsigned gap = previous30 ? (unsigned)((us-previous30)/1000) : 0;
            if (gap > max_gap) max_gap = gap;
            if (gap > 50) gaps50++;
            if (!frames30) first30 = us;
            previous30 = us;
            unsigned delay = (unsigned)((us-slots[i].arrived)/1000);
            delay_sum += delay;
            if (delay > delay_max) delay_max = delay;
            if (++frames30 == 200) report30();
        }
        if (clock30.count) {
            int64_t left = clock30.due3 - 3*esp_timer_get_time();
            wait = left <= 0 ? 0 : pdMS_TO_TICKS((left+2999)/3000);
        }
        display_unlock();
        ulTaskNotifyTake(pdTRUE, wait);
    }
}

static void flush_picture(void)   /* under mtx, synchronously: a VIEW, HELLO or STATUS after it lands on top */
{
    display_pic p; int y0, y1;
    display_lock();   /* also waits out a flush_task pass already under way */
    if (display_pic_take(bar_y, &p, &y0, &y1) && !vnc_busy()) put_picture(&p, y1, bar_y, status_text);   /* busy: dropped */
    display_unlock();
}

static void flush_cast(void)   /* the cast's changed blocks onto the screen; vnc.c swaps its buffer under the fb lock */
{
    const uint16_t *src; int sw, sh; display_pic p;
    display_lock();
    int64_t t = esp_timer_get_time();
    if (vnc_take(&src, &sw, &sh, &p)) {
        display_put_from(src, sw, sh, &p); display_present();
        __atomic_fetch_add(&vnc_blit_us, (uint32_t)(esp_timer_get_time() - t), __ATOMIC_RELAXED);   /* the stats line */
    }
    display_unlock();
}

static void set_bar(int on)
{
    bar_on = on;
    bar_y = on ? H - BAR_H : H;
    draw_bar();
}

static void draw_waiting(void)
{
    if (vnc_busy()) return;
    display_fill(0, 0, W, bar_y, C_BG);
    const char *t = "Waiting for the CardputerZero...";
    display_text((W - display_text_width(t)) / 2, bar_y / 2 - FONT_HEIGHT, t, C_FG, C_BG);
    const char *s = "cydscreen on the ESP32-P4 board, firmware " CYD_FW_VERSION;
    display_text((W - display_text_width(s)) / 2, bar_y / 2 + 8, s, C_DIM, C_BG);
    draw_bar();
    display_present();
    waiting_drawn = 1;
}

static void go_sleep(int l, uint8_t flags)   /* under mtx, after the ACK */
{
    if (pressed >= 0) {   /* a key held when it slept: the host hears it let go */
        uint8_t a[2] = { key_ids[pressed], 0 };
        cyd_send_unasked(l, CYD_KEY, a, 2);
        draw_key(pressed, 0);
    }
    sleep_bl = power_backlight_level();
    power_backlight(0);   /* fades out, then the panel off */
    if (!(flags & CYD_WAKE_KEEP_WIFI)) radio_pause();
    asleep = 1; sleep_link = l; sleep_flags = flags; wake_touch = 0; pressed = -1; wake_req = 0; sleep_gen = vnc_shown_gen();
    ESP_LOGI(TAG, "asleep (wake flags %u)", flags);
}

static void wake(const char *why)   /* under mtx: the waiting screen, so the host's next HELLO starts clean */
{
    if (!asleep) return;
    asleep = wake_touch = 0;   /* a finger lifted after a packet woke it presses nothing */
    if (!vnc_busy()) draw_waiting();   /* a cast that woke it owns the screen */
    power_backlight(sleep_bl);
    if (!(sleep_flags & CYD_WAKE_KEEP_WIFI)) radio_resume();
    ESP_LOGI(TAG, "awake: %s", why);
}

static void send_wake_key(int l)   /* KEY WAKE down and up: the host wakes the CardputerZero */
{
    uint8_t k[2] = { CYD_K_WAKE, 1 };
    cyd_send_unasked(l, CYD_KEY, k, 2);
    k[1] = 0;
    cyd_send_unasked(l, CYD_KEY, k, 2);
}

/* ---- packets ---- */
static void caps_reply(int l, uint8_t seq)
{
    uint32_t f = CYD_F_ZLIB | CYD_F_OTA | CYD_F_NO_BAR | CYD_F_WIFI_LINK | CYD_F_SCAN | CYD_F_TOUCH_MODE | CYD_F_KEEP_OFF |
                 CYD_F_BAR | CYD_F_JPEG_HW | CYD_F_STRETCH | CYD_F_ZOOM | CYD_F_VIEW_FIT | CYD_F_RAW | CYD_F_BULK |
                 CYD_F_NO_CRC | CYD_F_RADIO | CYD_F_LOG | CYD_F_SLEEP | (ble_cyd_caps() ? CYD_F_BLE_SCAN : 0) |
                 CYD_F_VNC | CYD_F_VNC_LISTEN | (sd_caps() ? CYD_F_SD : 0);
#ifdef CONFIG_P4_JP1_INPUTS
    if (jp1_ready()) f |= CYD_F_IO;
#endif
#ifdef CONFIG_P4_GROVE_UART
    if (l == CYD_L_UART) f &= ~(CYD_F_OTA | CYD_F_SLEEP);
#endif
    /* not yet: MONITOR/STORE (C6 CustomRpc),
     * DIAG, PROFILES (no memory profiles here), MULTITOUCH, AUDIO_*, CAMERA, MODBUS */
    uint8_t a[36] = { 1, CYD_BOARD_P4 };
    uint32_t v[3] = { 0xFFFF, (uint32_t)W * H, 1u << 20 };   /* max payload (u16 len), whole-screen rects, queue */
    memcpy(a + 2, v, 12);
    a[14] = 5;             /* GT911 touch points */
    a[15] = BAR_H;
    memcpy(a + 16, &f, 4);
    memcpy(a + 20, "JC4880P443", 10);
    send(l, CYD_CAPS_R, seq, a, sizeof a);
}

static void hello(int l, uint8_t seq, const uint8_t *p, uint16_t len)
{
    if (l == CYD_L_USB) bulk_nocrc = rx_bulk && len >= 5 && (p[4] & CYD_HELLO_NO_CRC);   /* each USB HELLO decides anew; Wi-Fi's never */
    uint32_t b = len >= 4 ? (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24 : 0;
    if (b < 9600 || b > 5000000) return nak(l, seq, CYD_E_RANGE);   /* a CDC port has no baud: checked as the CYD does */
    touch_mode = 0;
    pressed = -1;
    if (!vnc_busy()) display_view(0, 0, 0, 0);   /* a new link starts 1:1 (a cast keeps the screen: Review Focus 1) */
    set_bar(!(len >= 5 && (p[4] & CYD_HELLO_NO_BAR)));
    uint8_t a[8 + sizeof CYD_FW_VERSION] = { CYD_PROTO_VERSION, W & 0xFF, W >> 8, H & 0xFF, H >> 8,
                                             (uint8_t)(bar_y & 0xFF), (uint8_t)(bar_y >> 8), 1 | CYD_PANEL_HAS_CAPS };
    memcpy(a + 8, CYD_FW_VERSION, sizeof CYD_FW_VERSION - 1);
    send(l, CYD_HELLO_ACK, seq, a, sizeof a - 1);
#ifdef CONFIG_P4_GROVE_UART
    if (l == CYD_L_UART) grove_uart_speed(b);
#endif
    if (waiting_drawn || !ever_linked) { if (!vnc_busy()) display_fill(0, 0, W, bar_y, C_BG); waiting_drawn = 0; }
    linked[l] = 1; active = l; ever_linked = 1;
    if (power_backlight_level() == 0) power_backlight(POWER_BOOT_BL);
    ESP_LOGI(TAG, "host linked over %s", l == CYD_L_USB ? "USB" : l == CYD_L_TCP ? "Wi-Fi" : AUX_LINK_NAME);
    app_valid();
}

static void ota_packet(int l, uint8_t type, uint8_t seq, const uint8_t *p, uint16_t len)
{
    if (type == CYD_OTA_BEGIN) {
        if (len != 36) return nak(l, seq, CYD_E_LENGTH);
        app_valid();   /* a host is updating it: it links (and esp_ota_begin refuses while pending verify) */
        if (ota_part) { esp_ota_abort(ota_h); ota_part = NULL; }
        memcpy(&ota_size, p, 4);
        memcpy(ota_md5, p + 4, 32); ota_md5[32] = 0;
        ota_part = esp_ota_get_next_update_partition(NULL);
        if (!ota_part || ota_size > ota_part->size || esp_ota_begin(ota_part, OTA_WITH_SEQUENTIAL_WRITES, &ota_h) != ESP_OK) {   /* erase as the data comes: erasing the whole 2.3 MB image up front outlasted the host's wait */
            ota_part = NULL;
            return nak(l, seq, CYD_E_RANGE);
        }
        ota_done = 0;
        esp_rom_md5_init(&ota_md5_ctx);
        snprintf(status_text, sizeof status_text, "updating the firmware...");
        draw_status(); display_present();
        return ack(l, seq);
    }
    if (type == CYD_OTA_DATA) {
        if (len < 5 || !ota_part) return nak(l, seq, CYD_E_LENGTH);
        uint32_t off; memcpy(&off, p, 4);
        if (off != ota_done) return off < ota_done ? ack(l, seq) : nak(l, seq, CYD_E_RANGE);   /* a resend */
        if (esp_ota_write(ota_h, p + 4, len - 4) != ESP_OK) return nak(l, seq, CYD_E_RLE);
        esp_rom_md5_update(&ota_md5_ctx, p + 4, len - 4);
        uint32_t before = ota_done * 10 / (ota_size ? ota_size : 1);
        ota_done += len - 4;
        if (ota_done * 10 / (ota_size ? ota_size : 1) != before) {
            snprintf(status_text, sizeof status_text, "updating the firmware... %u%%", (unsigned)((uint64_t)ota_done * 100 / ota_size));
            draw_status(); display_present();
        }
        return ack(l, seq);
    }
    /* OTA_END: size and MD5 must match, then boot into it */
    uint8_t d[16]; char hex[33];
    int ok = ota_part && ota_done == ota_size;
    if (ok) {
        esp_rom_md5_final(d, &ota_md5_ctx);
        for (int i = 0; i < 16; i++) snprintf(hex + 2 * i, 3, "%02x", d[i]);
        ok = !strncasecmp(hex, ota_md5, 32) && esp_ota_end(ota_h) == ESP_OK && esp_ota_set_boot_partition(ota_part) == ESP_OK;
    }
    if (!ok) {
        if (ota_part) esp_ota_abort(ota_h);
        ota_part = NULL;
        snprintf(status_text, sizeof status_text, "firmware update failed: still the old one");
        draw_status(); display_present();
        return nak(l, seq, CYD_E_RLE);
    }
    ESP_LOGI(TAG, "new firmware in %s: pending verify after the restart (rolled back unless it links)", ota_part->label);
    ack(l, seq);
    snprintf(status_text, sizeof status_text, "firmware updated: restarting...");
    draw_status(); display_present();
    vTaskDelay(pdMS_TO_TICKS(l == CYD_L_TCP ? 500 : 300));   /* the ACK leaves first */
    esp_restart();
}

static void cast_state_send(void)   /* under mtx: VNC_STATE unasked on the active link */
{
    uint8_t a[224];
    if (active >= 0) send(active, CYD_VNC_STATE, -1, a, vnc_state(a));
}

static void handle(int l, uint8_t type, uint8_t seq, const uint8_t *p, uint16_t len)
{
#ifdef CONFIG_P4_GROVE_UART
    if (l == CYD_L_UART && (type == CYD_OTA_BEGIN || type == CYD_OTA_DATA ||
        type == CYD_OTA_END || type == CYD_SLEEP)) return nak(l, seq, CYD_E_TYPE);
#endif
    if (vnc_busy() && (type == CYD_RECT || type == CYD_FILL || type == CYD_ZRECT || type == CYD_RAWRECT || type == CYD_JPEG ||
                       type == CYD_VIEW))
        return ack(l, seq);   /* the cast owns the screen: ACKed, not drawn */
    switch (type) {
    case CYD_HELLO: return hello(l, seq, p, len);
    case CYD_CAPS: return caps_reply(l, seq);
#ifdef CONFIG_P4_JP1_INPUTS
    case CYD_JP1_GET: {
        if (len) return nak(l, seq, CYD_E_LENGTH);
        if (!jp1_ready()) return nak(l, seq, CYD_E_TYPE);
        uint8_t reply[3 * JP1_COUNT];
        uint64_t levels = jp1_levels();
        for (size_t i = 0; i < JP1_COUNT; ++i) {
            reply[i*3] = jp1_inputs[i].contact;
            reply[i*3+1] = jp1_inputs[i].gpio;
            reply[i*3+2] = (levels >> jp1_inputs[i].gpio) & 1;
        }
        return send(l, CYD_JP1_INFO, seq, reply, sizeof reply);
    }
#endif
    case CYD_PING: {
        uint16_t e[20] = { 0 };
        e[4] = (uint16_t)pkt_ok[l]; e[5] = (uint16_t)pkt_bad[l];
        e[11] = (uint16_t)pkt_ok[!l]; e[12] = (uint16_t)pkt_bad[!l];
        return send(l, CYD_PONG, seq, (const uint8_t *)e, sizeof e);
    }
    case CYD_RECT: case CYD_FILL: case CYD_ZRECT: case CYD_RAWRECT: {
        if (len < 8) return nak(l, seq, CYD_E_LENGTH);
        uint16_t x = cyd_u16(p), y = cyd_u16(p + 2), w = cyd_u16(p + 4), h = cyd_u16(p + 6);
        if (!w || !h || x + w > W || y + h > H) return nak(l, seq, CYD_E_RANGE);
        if (type == CYD_FILL) {
            if (len != 10) return nak(l, seq, CYD_E_LENGTH);
            display_fill(x, y, w, h, cyd_u16(p + 8));
            return ack(l, seq);
        }
        size_t npix = (size_t)w * h;
        panel_blit b = { x, y, w, h, PANEL_ENC_RAW, 1 };
        if (type == CYD_RAWRECT) {
            if (len != 8 + npix * 2) return nak(l, seq, CYD_E_LENGTH);
            display_blit(&b, (const uint16_t *)(p + 8));   /* straight from the packet (2-aligned: the buffer + 8) */
            return ack(l, seq);
        } else if (type == CYD_RECT) {
            if (cyd_rle_decode(p + 8, len - 8, pix, npix)) return nak(l, seq, CYD_E_RLE);
        } else {
            size_t out = tinfl_decompress_mem_to_mem(pix, npix * 2, p + 8, len - 8, TINFL_FLAG_PARSE_ZLIB_HEADER);
            if (out != npix * 2) return nak(l, seq, CYD_E_RLE);
        }
        display_blit(&b, pix);
        return ack(l, seq);
    }
    case CYD_JPEG:
        if (len < 6) return nak(l, seq, CYD_E_LENGTH);
        if (cyd_u16(p) >= W || cyd_u16(p + 2) >= bar_y) return nak(l, seq, CYD_E_RANGE);
        return display_jpeg_at(cyd_u16(p), cyd_u16(p + 2), p + 4, len - 4, bar_y) == ESP_OK ? ack(l, seq) : nak(l, seq, CYD_E_RLE);
    case CYD_VIEW: {   /* u16 picture height [u8 zoom [u16 picture width (VIEW_FIT)]]: scaled to the area by the PPA */
        if (len != 2 && len != 3 && len != 5 && len != 6) return nak(l, seq, CYD_E_LENGTH);
        if (len == 6 && (p[5] != 30 || l != CYD_L_TCP || W != 800 || bar_y != 480))
            return nak(l, seq, CYD_E_RANGE);
        uint16_t vh = cyd_u16(p), vw = len >= 5 ? cyd_u16(p + 3) : W;
        if (vh > bar_y || !vw || vw > W) return nak(l, seq, CYD_E_RANGE);
        buffer_mode(len == 6);
        display_view(vw, vh, len >= 3 && p[2], bar_y);
        return ack(l, seq);
    }
    case CYD_BACKLIGHT:
        if (len != 1) return nak(l, seq, CYD_E_LENGTH);
        power_backlight(p[0]);
        return ack(l, seq);
    case CYD_STATUS: {
        uint16_t n = len < 60 ? len : 60;
        memcpy(status_text, p, n); status_text[n] = 0;
        draw_status();
        return ack(l, seq);
    }
    case CYD_BAR:
        if (len != 1) return nak(l, seq, CYD_E_LENGTH);
        set_bar(p[0] != 0);
        return ack(l, seq);
    case CYD_TOUCH_MODE:
        if (len != 1) return nak(l, seq, CYD_E_LENGTH);
        touch_mode = p[0] != 0;
        return ack(l, seq);
    case CYD_WIFI_SET: {
        int e = wifi_cyd_set(p, len);
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_WIFI_GET: {
        uint8_t a[80];
        return send(l, CYD_WIFI_INFO, seq, a, wifi_cyd_info(a));
    }
    case CYD_SCAN: {
        if (len != 3) return nak(l, seq, CYD_E_LENGTH);
        if (p[0] != CYD_SCAN_WIFI || !cyd_u16(p + 1)) return nak(l, seq, CYD_E_RANGE);
        int e = wifi_cyd_scan(l, cyd_u16(p + 1));
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_BLE_SCAN: {
        if (len != 2) return nak(l, seq, CYD_E_LENGTH);
        int e = ble_cyd_scan(l, cyd_u16(p));
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_RADIO:
        if (len != 2) return nak(l, seq, CYD_E_LENGTH);
        radio_set(p[0] != 0, p[1] != 0);
        return ack(l, seq);
    case CYD_LOG_FETCH: {   /* u32 from -> LOG_DATA: u32 start, u32 end, up to 240 bytes of the board's log (cydscreen's reader caps replies) */
        if (len < 4) return nak(l, seq, CYD_E_LENGTH);
        uint32_t from, st, en;
        memcpy(&from, p, 4);
        static uint8_t buf[8 + 240];
        size_t n = logbuf_read(from, buf + 8, 240, &st, &en);
        memcpy(buf, &st, 4); memcpy(buf + 4, &en, 4);
        return send(l, CYD_LOG_DATA, seq, buf, (uint16_t)(8 + n));
    }
    case CYD_RADIO_GET: {
        uint8_t a[40];
        return send(l, CYD_RADIO_INFO, seq, a, radio_info(a));
    }
    case CYD_SD_GET: {
        if (!sd_caps()) return nak(l, seq, CYD_E_TYPE);
        uint8_t a[64];
        send(l, CYD_SD_INFO, seq, a, sd_info(a));
        return sd_get(l);
    }
    case CYD_SD_MODE:
        if (!sd_caps()) return nak(l, seq, CYD_E_TYPE);
        if (len != 1) return nak(l, seq, CYD_E_LENGTH);
        if (p[0] > CYD_SD_MODE_OFF || (p[0] == CYD_SD_MODE_CP0 && l == CYD_L_TCP)) return nak(l, seq, CYD_E_RANGE);   /* the drive is on USB */
        ack(l, seq);
        return sd_mode(l, p[0]);
    case CYD_SLEEP:
        if (l == CYD_L_TCP) return nak(l, seq, CYD_E_TYPE);   /* Wi-Fi stops with it: nothing would wake it there */
        vnc_stop();   /* a cast ends first (its task gives the screen back and sends the state) */
        ack(l, seq);
        return go_sleep(l, len ? p[0] : 0);
    case CYD_VNC_START: {
        int e = vnc_start(p, len);
        memset((uint8_t *)p, 0, len);   /* the password: vnc_start has its copy (p is the parser's own buffer) */
        if (e) return nak(l, seq, (uint8_t)e);
        ack(l, seq);
        return cast_state_send();   /* CONNECTING, before the task's next state (it sends under mtx) */
    }
    case CYD_VNC_STOP:
        vnc_stop();
        return ack(l, seq);
    case CYD_VNC_SCAN: {
        if (len != 2) return nak(l, seq, CYD_E_LENGTH);
        uint16_t ms = cyd_u16(p);
        int e = wifi_cyd_vnc_scan(l, ms < 1000 ? 1000 : ms > 10000 ? 10000 : ms);
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_VNC_KEY: {
        int e = vnc_key(p, len);
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_VNC_GET: {
        uint8_t a[224];
        return send(l, CYD_VNC_STATE, seq, a, vnc_state(a));
    }
    case CYD_VNC_LISTEN:
        if (len != 1) return nak(l, seq, CYD_E_LENGTH);
        vnc_listen(p[0] != 0);
        return ack(l, seq);
    case CYD_VNC_APPROVE: {
        int e = vnc_approve(p, len);
        /* a password: vnc_approve has its copy. p is always parser[l].buf, the PSRAM heap buffer cyd_feed_buf copies every
         * payload into (writable RAM, whatever the link: the CDC's static buf, bulk's internal-RAM ring and the TCP task's
         * static buf all go through cyd_rx, which never hands them on). Those rx buffers themselves aren't wiped here */
        memset((uint8_t *)p, 0, len);
        return e ? nak(l, seq, (uint8_t)e) : ack(l, seq);
    }
    case CYD_VNC_ALLOWED: {
        const uint8_t *a;
        int n = vnc_allowed(p, len, &a);
        return n < 0 ? nak(l, seq, (uint8_t)-n) : send(l, CYD_VNC_ALLOWED_R, seq, a, (uint16_t)n);
    }
    case CYD_OTA_BEGIN: case CYD_OTA_DATA: case CYD_OTA_END:
        return ota_packet(l, type, seq, p, len);
    default:   /* MONITOR, MON_*, DIAG: not advertised in CAPS */
        return nak(l, seq, CYD_E_TYPE);
    }
}

/* Watch only an in-progress display command under the protocol mutex.
 * No traffic, a disconnected peer, OTA writes and sleep never arm this timer.
 * One restart per power cycle prevents repeated resets on a persistent fault. */
static uint32_t display_since;
RTC_NOINIT_ATTR static uint32_t stall_marker;
#define STALL_MARKER 0xc1d51205u

static void display_guard(void *unused)
{
    (void)unused;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(500));
        uint32_t t = __atomic_load_n(&display_since, __ATOMIC_ACQUIRE);
        if (t && (uint32_t)now_ms() - t >= 10000 &&
                __atomic_load_n(&display_since, __ATOMIC_ACQUIRE) == t) {
            stall_marker = STALL_MARKER;
            esp_restart();
        }
    }
}

int64_t cyd_rx(int l, int bulk, const uint8_t *data, size_t n)
{
    int64_t t0 = esp_timer_get_time();
    xSemaphoreTake(mtx, portMAX_DELAY);
    int64_t waited = esp_timer_get_time() - t0;
    if (l == CYD_L_USB) {
        usb_session_check();
        if (bulk != rx_bulk) parser_reset[l] = 1;   /* the other interface: a packet cut off on the old one is dropped */
        rx_bulk = bulk;
    }
#ifdef CONFIG_P4_GROVE_UART
    if (l == CYD_L_UART && now_ms() - last_rx[l] >= 2400) parser_reset[l] = 1;
#endif
    last_rx[l] = now_ms();
    if (parser_reset[l]) { parser_reset[l] = 0; cyd_parser_init(&parser[l], parser[l].buf, parser[l].cap); }
    int drew = 0, cpu_drew = 0, ready = 0;   /* cpu_drew: the CPU drew into fb (not only the canvas): its cache goes out below */
    for (size_t i = 0; i < n;) {
        int r;
        parser[l].nocrc = (uint8_t)no_crc(l);   /* per packet: a HELLO may have just changed it */
        i += cyd_feed_buf(&parser[l], data + i, n - i, &r);
        if (r == CYD_PACKET) {
            if (parser[l].type == CYD_HELLO || active == l) last_host_ms = now_ms();
            pkt_ok[l]++;
            wake("a packet");
            uint8_t t = parser[l].type;
            int pic = t == CYD_RECT || t == CYD_FILL || t == CYD_ZRECT || t == CYD_RAWRECT || t == CYD_JPEG;
            int watch = l == CYD_L_TCP && !ota_part &&
                (pic || t == CYD_VIEW || t == CYD_WIFI_GET || t == CYD_PING);
            if (watch) __atomic_store_n(&display_since, (uint32_t)now_ms(), __ATOMIC_RELEASE);
            if (buffered && (t == CYD_HELLO || t == CYD_SLEEP || t == CYD_BAR || vnc_busy()))
                buffer_mode(0);
            if (!pic) flush_picture();      /* the pictures before it first: a VIEW, HELLO or STATUS lands on top. It
                                             * waits out a flush_task pass under mtx (a PING once a second: rare) */
            cpu_drew |= !pic || !display_pic_begin();   /* a picture: into the canvas, the PPA puts it on the panel */
            handle(l, t, parser[l].seq, parser[l].buf, parser[l].len);
            if (pic) {
                int whole = display_pic_end();
                if (buffered && whole && l == CYD_L_TCP) queue_picture();
                else {
                    if (buffered && t != CYD_JPEG) buffer_mode(0);
                    ready |= whole;
                }
            }
            if (watch) __atomic_store_n(&display_since, 0, __ATOMIC_RELEASE);
            drew = 1;
        } else if (r == CYD_BADCRC) {
            pkt_bad[l]++;
            nak(l, parser[l].seq, CYD_E_CRC);
        } else if (r == CYD_TOOLONG) {
            pkt_bad[l]++;
        }
    }
    if (drew && !flush_tsk) flush_picture();   /* no flush task: per cyd_rx call, as before 1.0.6 */
    if (cpu_drew) display_present();   /* not per picture packet: it would wait out a flush_task pass under mtx */
    xSemaphoreGive(mtx);
    /* Partial TCP/USB reads must not reserve a display interval. */
    if (flush_tsk && drew) xTaskNotify(flush_tsk, ready ? FLUSH_FRAME : FLUSH_BAND, eSetBits);
    return waited;
}

void cyd_flush(void)
{
    xSemaphoreTake(mtx, portMAX_DELAY);
    flush_picture();
    if (vnc_busy()) flush_cast();
    display_present();
    xSemaphoreGive(mtx);
}

/* One PPA pass per frame instead of per packet: a rotated band costs a strided DMA over the whole fb height. Never
 * called from TinyUSB's task. It holds mtx only to take the pass (the changed union, view and status), not for the
 * pass itself, so cyd_rx keeps parsing into the canvas meanwhile: what lands during a pass is in the next take, and
 * nothing is lost. The PPA may read a canvas band that is half rewritten, so one frame can briefly show a torn
 * update; the next pass puts it right. Lock order: mtx, then the fb lock; never mtx while holding the fb lock. */
static void flush_task(void *arg)
{
    (void)arg;
    int64_t last = 0;
    for (;;) {
        uint32_t flags = 0;
        xTaskNotifyWait(0, UINT32_MAX, &flags, portMAX_DELAY);
        int64_t first = now_ms();
        /* Batch rectangular bands, but a whole JPEG needs no quiet period. */
        while (!(flags & FLUSH_FRAME) && now_ms() - first < FRAME_MS &&
               xTaskNotifyWait(0, UINT32_MAX, &flags, pdMS_TO_TICKS(QUIET_MS))) {}
        int64_t wait = last + FRAME_MS - now_ms();
        if (wait > 0) vTaskDelay(pdMS_TO_TICKS(wait));
        display_pic p; int y0, y1, by; char st[sizeof status_text];
        xSemaphoreTake(mtx, portMAX_DELAY);
        display_lock();   /* before mtx goes: cyd_flush (under mtx) then waits for this whole pass */
        int busy = vnc_busy();
        int any = display_pic_take(bar_y, &p, &y0, &y1) && !busy;   /* a cast owns the screen: the host's pending
                                                                     * picture is dropped (it redraws after) */
        if (any || busy) last = now_ms();
        by = bar_y;
        memcpy(st, status_text, sizeof st);
        xSemaphoreGive(mtx);
        if (any) put_picture(&p, y1, by, st);   /* a STATUS or BAR meanwhile draws after it (it waits for the fb lock) */
        if (busy) flush_cast();
        display_unlock();
    }
}

/* The parser restarts at the link's next bytes, in cyd_rx under mtx: not here, which is TinyUSB's task, while the bulk
 * task may be mid-feed (and taking mtx here could wait on a bulk reply that needs TinyUSB's task). */
void cyd_link_up(int l) { parser_reset[l] = 1; last_rx[l] = now_ms(); }

/* mount: a new host session, CRC and the CDC until a HELLO says not. Not at resume: the suspended session goes on. Applied
 * under mtx at the next cyd_rx or touch (this is TinyUSB's task, and bulk_task may be mid-parse) */
void cyd_usb_session(void) { usb_fresh = 1; }

/* TinyUSB's task: DTR/RTS changed (cydscreen's pulse_reset). The wake is cyd_tick's: not under mtx here */
void cyd_usb_line_state(void) { if (asleep) wake_req = 1; }

/* From TinyUSB's task (unmount, suspend) this waits for mtx; if bulk_task holds it while bulk_send waits for TinyUSB's
 * task, bulk_send gives up after 0.5 s and the cycle breaks (it was so before 1.0.10 too) */
void cyd_link_down(int l)
{
    xSemaphoreTake(mtx, portMAX_DELAY);
    if (linked[l]) ESP_LOGW(TAG, "%s link lost", l == CYD_L_USB ? "USB" : l == CYD_L_TCP ? "Wi-Fi" : AUX_LINK_NAME);
    linked[l] = 0;
    if (l == CYD_L_TCP) buffer_mode(0);
    if (active == l) {
        active = -1;
        for (int i = 0; i < CYD_LINKS; ++i)
            if (linked[i]) { active = i; break; }
    }
    xSemaphoreGive(mtx);
}

void cyd_tick(void)
{
    int64_t now = now_ms();
    for (int l = 0; l < CYD_LINKS; l++)
        if (linked[l] && now - last_rx[l] > LINK_IDLE_MS)
            cyd_link_down(l);   /* the CRC mode stays: a quiet host keeps its session (only a mount clears it) */
    xSemaphoreTake(mtx, portMAX_DELAY);
    if (wake_req) { wake_req = 0; wake("the USB line state"); }
    uint32_t g = vnc_shown_gen();   /* ASKING or ON: a bare TCP connect (CONNECTING) wakes nothing */
    if (asleep && g && g != sleep_gen) { send_wake_key(sleep_link); wake("a cast came in"); }   /* KEEP_WIFI: the listener's */
    /* Keep the last picture through a short cable / radio handover. */
    if (active < 0 && !waiting_drawn && !asleep && now - last_host_ms >= 9000) draw_waiting();
    int listen = !asleep || (sleep_flags & CYD_WAKE_KEEP_WIFI);
    xSemaphoreGive(mtx);
    power_link_tick(active >= 0 || vnc_busy());   /* a cast is never dimmed for want of cp0 */
    vnc_tick(listen);   /* asleep: no listener (Accept casts), unless the host kept the Wi-Fi up */
}

/* ---- the cast (vnc.c) ---- */
void cyd_cast_state(void)
{
    xSemaphoreTake(mtx, portMAX_DELAY);
    if (vnc_busy()) buffer_mode(0);
    cast_state_send();
    xSemaphoreGive(mtx);
}

void cyd_cast_ended(void)   /* the screen back: black, the key bar and status line (or the waiting screen) */
{
    xSemaphoreTake(mtx, portMAX_DELAY);
    if (!vnc_busy() && !asleep) {   /* a new cast may own it already; asleep: wake() draws */
        display_view(0, 0, 0, bar_y);   /* 1:1, the picture area black until cydscreen redraws */
        if (active >= 0) { draw_bar(); draw_status(); } else draw_waiting();
        display_present();
    }
    xSemaphoreGive(mtx);
}

void cyd_cast_dirty(void) { if (flush_tsk) xTaskNotify(flush_tsk, FLUSH_BAND, eSetBits); }

void cyd_touch(uint8_t id, int down, int x, int y)
{
    xSemaphoreTake(mtx, portMAX_DELAY);
    if (vnc_busy()) { vnc_touch(id, down, x, y); xSemaphoreGive(mtx); return; }   /* touch is the cast's mouse */
    if (id != 0) { xSemaphoreGive(mtx); return; }   /* one finger until MULTITOUCH: the first */
    usb_session_check();   /* a key after a remount goes on the CDC, with its CRC */
    if (asleep) {   /* a finger lifted after a press wakes it, if the host asked for that */
        if (!(sleep_flags & CYD_WAKE_TOUCH)) {}
        else if (down) wake_touch = 1;
        else if (wake_touch) { wake_touch = 0; send_wake_key(sleep_link); wake("a touch"); }
        xSemaphoreGive(mtx);
        return;
    }
    int l = active;
    if (down && !wake_touch && power_backlight_level() == 0 && l >= 0) wake_touch = 1;   /* dark: wake, press nothing */
    if (wake_touch) {
        if (!down) {
            wake_touch = 0;
            send_wake_key(l);
        }
    } else if (bar_on && (pressed >= 0 || (down && y >= bar_y))) {   /* the key bar (a press that started there) */
        int k = x * NKEYS / W;
        if (k < 0) k = 0;
        if (k >= NKEYS) k = NKEYS - 1;
        if (down && pressed < 0) {
            pressed = k; draw_key(k, 1); display_present();
            uint8_t a[2] = { key_ids[k], 1 };
            if (l >= 0) cyd_send_unasked(l, CYD_KEY, a, 2);
        } else if (!down && pressed >= 0) {
            uint8_t a[2] = { key_ids[pressed], 0 };
            if (l >= 0) cyd_send_unasked(l, CYD_KEY, a, 2);
            draw_key(pressed, 0); display_present();
            pressed = -1;
        }
    } else if (touch_mode && l >= 0 && y < bar_y) {   /* raw touch on the picture */
        int64_t now = now_ms();
        if (!down || now - touch_sent_at >= TOUCH_MOVE_MS) {
            touch_sent_at = now;
            uint8_t a[5] = { (uint8_t)x, (uint8_t)(x >> 8), (uint8_t)y, (uint8_t)(y >> 8), (uint8_t)(down != 0) };
            cyd_send_unasked(l, CYD_TOUCH, a, 5);
        }
    }
    xSemaphoreGive(mtx);
}

void cyd_init(void)
{
    mtx = xSemaphoreCreateMutex();
    txmtx = xSemaphoreCreateMutex();
    app_boot_check();
    if (esp_reset_reason() != ESP_RST_SW) stall_marker = 0;
    if (stall_marker != STALL_MARKER) {
        if (xTaskCreate(display_guard, "display_guard", 3072, NULL, 6, NULL) != pdPASS)
            ESP_LOGE(TAG, "display guard unavailable");
    } else ESP_LOGW(TAG, "recovered a stalled display command, guard disabled until power cycle");
    display_size(&W, &H);
    bar_y = H - BAR_H;
    pix = heap_caps_malloc((size_t)W * H * 2, MALLOC_CAP_SPIRAM);
    txbuf = heap_caps_malloc(CYD_OVERHEAD + 0xFFFF, MALLOC_CAP_SPIRAM);
    for (int l = 0; l < CYD_LINKS; l++)
        cyd_parser_init(&parser[l], heap_caps_malloc(0xFFFF, MALLOC_CAP_SPIRAM), 0xFFFF);
    draw_waiting();
    vnc_init();
    if (xTaskCreate(present30, "present30", 4096, NULL, 6, &presenter) != pdPASS)
        presenter = NULL;
    if (xTaskCreate(flush_task, "cyd_flush", 4096, NULL, 5, &flush_tsk) != pdPASS) {   /* the USB tasks' priority */
        flush_tsk = NULL;
        ESP_LOGE(TAG, "no flush task: the picture goes on per received chunk");
    }
}
