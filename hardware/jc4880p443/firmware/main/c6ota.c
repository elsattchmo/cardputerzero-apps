/* The ESP32-C6 radio co-processor: the Wi-Fi and Bluetooth switches (NVS "cydradio", both on by default), its power and
 * its esp_hosted firmware. One task does all of it, so cydproto and the USB link never wait for the C6:
 *  - a switch on: esp_hosted connects (it pulses the C6's reset itself), the C6's version is read and, when it is older
 *    than the image embedded here (c6/network_adapter-*.bin, see README "The C6"), the C6 is updated over SDIO once per
 *    power-on (an RTC no-init flag survives esp_restart, not a power cycle: it never loops), then the P4 restarts so
 *    esp_hosted resets the C6 into the new image; then Wi-Fi is started as its switch says.
 *    Bluetooth LE (ble.c) is started or stopped as its switch says.
 *  - both off: Bluetooth and Wi-Fi stop. Before the C6 first started this power-on it is held in reset (esp_hosted's
 *    reset pin, GPIO54) and never connected. Once it has started, esp_hosted is never torn down again: the C6 idles
 *    with its Wi-Fi stopped and deinitialised and its BLE controller disabled (the lowest power reachable without a
 *    deinit: esp_hosted 2.13's power-save API is for the host sleeping, not the C6), RADIO_INFO says OFF with the
 *    version still known ("off, idle"; held in reset has no version), and the next switch on restarts Wi-Fi / BLE on
 *    the live transport. Re-creating esp_hosted needs its two transport pools (38,464 + 47,680 bytes of internal DMA
 *    RAM, one block each) again, and on the board they no longer fit after a deinit (1.1.13 asserted; 1.1.14's
 *    reserve didn't hold: 47,104 largest block). A start with too little internal RAM ends FAILED, and a start stuck
 *    for WD_S restarts the P4 (once per power-on).
 *  - paused (cydproto SLEEP): the station stopped (esp_wifi_stop) and BLE scans off; the C6 and esp_hosted stay up
 *    (up to 1.1.13 the C6 was held in reset: ~20-30 mA less, but every wake re-created esp_hosted). Resumed, the
 *    station starts again. A pause never sets `switched`, so it never triggers the restart-once recovery.
 * Proven in the spike (branch spike/c6-ota, SPIKE.md): 2.3.2 -> 2.13.1 in 11 s. */
#include "cyd.h"
#include "cydproto.h"
#include <inttypes.h>
#include <stdio.h>
#include <string.h>
#include "driver/gpio.h"
#include "esp_attr.h"
#include "esp_heap_caps.h"
#include "esp_hosted.h"
#include "esp_hosted_misc.h"
#include "esp_hosted_ota.h"
#include "esp_log.h"
#include "esp_system.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs.h"

static const char *TAG = "c6";
extern const uint8_t img[] asm("_binary_network_adapter_2_13_1_bin_start");
extern const uint8_t img_end[] asm("_binary_network_adapter_2_13_1_bin_end");

#define RST_PIN CONFIG_ESP_HOSTED_GPIO_SLAVE_RESET_SLAVE
#ifdef CONFIG_ESP_HOSTED_RESET_GPIO_ACTIVE_LOW
#define RST_HOLD 1   /* esp_hosted's "inactive" level: the C6 in reset */
#else
#define RST_HOLD 0
#endif

#define MAGIC 0xC60A7A11u
/* rtc_state bits, this power-on: UPD_TRIED / UPD_DONE the C6 update attempted / finished OK, RECOVERED the P4 restarted
 * once to retry a C6 that failed to start */
RTC_NOINIT_ATTR static uint32_t rtc_magic, rtc_state;
#define UPD_TRIED 1u
#define UPD_DONE 2u
#define RECOVERED 4u
static volatile int switched;   /* a RADIO changed a switch since the C6 task last looked */
static volatile int paused;     /* SLEEP: the station stopped and no BLE scans, whatever the switches say */

static volatile uint8_t wifi_on = 1, bt_on = 1, state = CYD_C6_STARTING;
/* esp_hosted's constructor ran esp_hosted_init before app_main (its pools, not the C6): never deinit, never again */
static int live;         /* the C6 connected this power-on: from then on it only idles, never held in reset */
static int booting = 1;  /* the task's first pass: the only time the C6 is updated */
static char ver[32];     /* the C6's esp_hosted version, "" unknown */
static TaskHandle_t task_h;

#define START_SPARE (32 * 1024)  /* internal RAM a start needs: the connect, RPC, esp_wifi_init, NimBLE (internal) */
#define DMA_CAPS (MALLOC_CAP_INTERNAL | MALLOC_CAP_DMA | MALLOC_CAP_8BIT)
#define WD_S 45                  /* a start (connect retries: up to 100 x 200 ms) taking longer is stuck */
static esp_timer_handle_t wd_t;
static const char *wd_what;

static void heap_note(const char *when)
{
    ESP_LOGI(TAG, "heap %s: internal %u free, DMA-capable %u free / %u largest block; PSRAM %u free / %u largest", when,
             (unsigned)heap_caps_get_free_size(MALLOC_CAP_INTERNAL), (unsigned)heap_caps_get_free_size(DMA_CAPS),
             (unsigned)heap_caps_get_largest_free_block(DMA_CAPS), (unsigned)heap_caps_get_free_size(MALLOC_CAP_SPIRAM),
             (unsigned)heap_caps_get_largest_free_block(MALLOC_CAP_SPIRAM));
}

static void wd_fired(void *arg)   /* esp_timer's task: the C6 task is stuck inside esp_hosted */
{
    (void)arg;
    ESP_LOGE(TAG, "the C6 %s has taken over %d s: stuck", wd_what, WD_S);
    state = CYD_C6_FAILED;
    if (rtc_state & RECOVERED) { ESP_LOGE(TAG, "already restarted once this power-on: the radios stay failed"); return; }
    ESP_LOGW(TAG, "restarting the P4 (once this power-on)");
    rtc_state |= RECOVERED;
    esp_restart();
}

static void wd(const char *what)   /* NULL: done in time */
{
    if (!wd_t) return;
    esp_timer_stop(wd_t);
    if (what) { wd_what = what; esp_timer_start_once(wd_t, WD_S * 1000000LL); }
}

#define VER(a, b, c) ((uint32_t)(a) << 16 | (uint32_t)(b) << 8 | (uint32_t)(c))

static uint32_t image_version(char *txt, size_t n)   /* the embedded image's app descriptor; 0: not an ESP32-C6 app */
{
    uint32_t magic, a, b, c;
    if (img_end - img < 0x50 || img[0] != 0xE9 || (img[12] | img[13] << 8) != 13 /* ESP_CHIP_ID_ESP32C6 */) return 0;
    memcpy(&magic, img + 0x20, 4);   /* after the image header (24 bytes) and the first segment's (8) */
    if (magic != 0xABCD5432u) return 0;
    snprintf(txt, n, "%.31s", (const char *)img + 0x30);
    return sscanf(txt, "%" SCNu32 ".%" SCNu32 ".%" SCNu32, &a, &b, &c) == 3 ? VER(a, b, c) : 0;
}

static void update(uint32_t maj, uint32_t min)   /* returns only when it didn't update (else the P4 restarts) */
{
    size_t len = img_end - img;
    rtc_state = (rtc_state & RECOVERED) | UPD_TRIED;
    int64_t t0 = esp_timer_get_time();
    ESP_LOGI(TAG, "update: ota_begin...");
    esp_err_t r = esp_hosted_slave_ota_begin();
    if (r != ESP_OK) { ESP_LOGE(TAG, "update: ota_begin failed: %s; the C6 keeps its firmware", esp_err_to_name(r)); return; }
    static uint8_t chunk[1480];   /* the esp_hosted example's chunk size; copied out of flash-mapped rodata */
    size_t off = 0, next_log = 0;
    while (off < len) {
        size_t n = len - off < sizeof chunk ? len - off : sizeof chunk;
        memcpy(chunk, img + off, n);
        r = esp_hosted_slave_ota_write(chunk, n);
        if (r != ESP_OK) {
            ESP_LOGE(TAG, "update: ota_write failed at %u: %s; the C6 keeps its firmware", (unsigned)off, esp_err_to_name(r));
            return;
        }
        off += n;
        if (off >= next_log || off == len) {
            ESP_LOGI(TAG, "update: %u / %u bytes (%lld ms)", (unsigned)off, (unsigned)len, (esp_timer_get_time() - t0) / 1000);
            next_log += 128 * 1024;
        }
    }
    r = esp_hosted_slave_ota_end();
    if (r != ESP_OK) { ESP_LOGE(TAG, "update: ota_end failed (image rejected?): %s", esp_err_to_name(r)); return; }
    if (VER(maj, min, 0) >= VER(2, 6, 0)) {   /* activate exists from slave 2.6.0; older ones switch slots in ota_end */
        r = esp_hosted_slave_ota_activate();
        if (r != ESP_OK) { ESP_LOGE(TAG, "update: ota_activate failed: %s", esp_err_to_name(r)); return; }
    }
    rtc_state = (rtc_state & RECOVERED) | UPD_DONE;
    ESP_LOGI(TAG, "update: sent in %lld ms; restarting the P4 in 6 s so esp_hosted resets the C6 into it",
             (esp_timer_get_time() - t0) / 1000);
    vTaskDelay(pdMS_TO_TICKS(6000));
    esp_restart();
}

static void up(void)
{
    state = CYD_C6_STARTING;
    if (live) {   /* idle since both radios went off: the transport is up, the caller restarts Wi-Fi / BLE */
        state = CYD_C6_READY;
        ESP_LOGI(TAG, "the C6 is back from idle (esp_hosted kept)");
        heap_note("C6 back");
        return;
    }
    ESP_LOGI(TAG, "starting the C6");
    if (heap_caps_get_free_size(MALLOC_CAP_INTERNAL) < START_SPARE) {
        heap_note("too low to start the C6");
        ESP_LOGE(TAG, "not enough memory to start the C6 (%u bytes of internal RAM wanted): radios failed", (unsigned)START_SPARE);
        state = CYD_C6_FAILED;
        return;
    }
    wd("start");
    sd_bus_lock();   /* esp_hosted initialises SDMMC slot 1: the SD card's slot 0 shares the host */
    esp_err_t c = esp_hosted_connect_to_slave();
    sd_bus_unlock();
    wd(NULL);
    heap_note("C6 started");
    if (c != ESP_OK) { ESP_LOGE(TAG, "the C6 doesn't answer"); state = CYD_C6_FAILED; return; }
    live = 1;
    esp_hosted_coprocessor_fwver_t v = { 0 };
    esp_err_t e = esp_hosted_get_coprocessor_fwversion(&v);
    char want[32] = "";
    uint32_t iv = image_version(want, sizeof want);
    if (e != ESP_OK) ESP_LOGW(TAG, "C6 version unknown (%s): not updating", esp_err_to_name(e));
    else {
        snprintf(ver, sizeof ver, "%" PRIu32 ".%" PRIu32 ".%" PRIu32, v.major1, v.minor1, v.patch1);
        ESP_LOGI(TAG, "C6 runs esp_hosted %s; embedded image %s", ver, iv ? want : "(not an ESP32-C6 app)");
        if (iv && VER(v.major1, v.minor1, v.patch1) < iv) {
            if (!booting) ESP_LOGW(TAG, "C6 older than the embedded image: updated at the next boot with a radio on");
            else if (rtc_state & (UPD_TRIED | UPD_DONE))
                ESP_LOGW(TAG, "update %s this power-on: not again (power-cycle the board to retry)",
                         rtc_state & UPD_DONE ? "already sent" : "already attempted");
            else update(v.major1, v.minor1);
        }
    }
    state = CYD_C6_READY;
    ESP_LOGI(TAG, "C6 ready");
}

static void down(void)
{
    ble_cyd_radio(0);   /* NimBLE stops while esp_hosted still carries its HCI */
    wifi_cyd_radio(0);
    state = CYD_C6_OFF;
    if (live) {   /* esp_hosted stays: re-creating it after a deinit runs out of memory */
        ESP_LOGI(TAG, "both radios off: the C6 idles (Wi-Fi and BLE stopped, esp_hosted kept)");
        heap_note("C6 idle");
        return;
    }
    gpio_set_level(RST_PIN, RST_HOLD);
    gpio_set_direction(RST_PIN, GPIO_MODE_OUTPUT);
    ver[0] = 0;
    ESP_LOGI(TAG, "both radios off: the C6 is held in reset (GPIO%d)", RST_PIN);
    heap_note("C6 off");
}

static void task(void *arg)
{
    (void)arg;
    for (;;) {
        int w = wifi_on, want = w || bt_on, sw = __atomic_exchange_n(&switched, 0, __ATOMIC_SEQ_CST);
        /* esp_hosted's connect retries are spent: only a restart retries, once per power-on and only when a RADIO
         * changed a switch (the host sends RADIO and WIFI_SET at every link: those mustn't reboot the board) */
        if (want && state == CYD_C6_FAILED && sw) {
            if (rtc_state & RECOVERED) {
                static int told;
                if (!told++) ESP_LOGE(TAG, "the C6 failed to start again: it stays off until the board is power-cycled");
            } else {
                ESP_LOGW(TAG, "retrying the C6 that failed to start: restarting the P4 (once this power-on)");
                rtc_state |= RECOVERED;
                vTaskDelay(pdMS_TO_TICKS(100));   /* the ACK of the RADIO that asked goes out first */
                esp_restart();
            }
        }
        if (want && state != CYD_C6_READY && state != CYD_C6_FAILED) {
            up();
            /* a notification that came while up() ran (the host's WIFI_SET at connect) mustn't restart the P4 at
             * once: only one after the failure does, so a dead C6 and a host that resends can't make a reboot loop */
            if (state == CYD_C6_FAILED) { ulTaskNotifyTake(pdTRUE, 0); switched = 0; }
        } else if (!want && state != CYD_C6_OFF) down();
        if (state == CYD_C6_READY) {
            int p = paused;
            wifi_cyd_hold(p); wifi_cyd_radio(w); ble_cyd_radio(bt_on);
            if (w && !p) wifi_cyd_sample();
            if (p) ble_cyd_scan_stop();
        }
        booting = 0;
        ulTaskNotifyTake(pdTRUE, portMAX_DELAY);   /* radio_apply: a switch or the Wi-Fi network changed */
    }
}

void radio_start(void)
{
    if (rtc_magic != MAGIC) { rtc_magic = MAGIC; rtc_state = 0; }   /* a power-on: RTC memory is random */
    nvs_handle_t h;
    if (nvs_open("cydradio", NVS_READONLY, &h) == ESP_OK) {
        uint8_t v;
        if (nvs_get_u8(h, "wifi", &v) == ESP_OK) wifi_on = v != 0;
        if (nvs_get_u8(h, "bt", &v) == ESP_OK) bt_on = v != 0;
        nvs_close(h);
    }
    ESP_LOGI(TAG, "radios: Wi-Fi %s, Bluetooth %s", wifi_on ? "on" : "off", bt_on ? "on" : "off");
    wifi_cyd_init();
    ble_cyd_init();
    esp_timer_create_args_t ta = { .callback = wd_fired, .name = "c6_wd" };
    esp_timer_create(&ta, &wd_t);
    heap_note("at boot");
    xTaskCreate(task, "c6", 8192, NULL, 4, &task_h);
}

void radio_apply(void) { if (task_h) xTaskNotifyGive(task_h); }   /* before radio_start: its first pass applies */
void radio_pause(void) { paused = 1; radio_apply(); }
void radio_resume(void) { paused = 0; radio_apply(); }

void radio_set(int w, int b)
{
    if (wifi_on == (w != 0) && bt_on == (b != 0)) return;   /* the host sends it at every link: no flash write, no retry */
    wifi_on = (uint8_t)(w != 0); bt_on = (uint8_t)(b != 0);
    switched = 1;
    nvs_handle_t h;
    esp_err_t e = nvs_open("cydradio", NVS_READWRITE, &h);
    if (e == ESP_OK) {
        e = nvs_set_u8(h, "wifi", wifi_on);
        if (e == ESP_OK) e = nvs_set_u8(h, "bt", bt_on);
        if (e == ESP_OK) e = nvs_commit(h);
        nvs_close(h);
    }
    if (e != ESP_OK) ESP_LOGE(TAG, "radio switches not saved (%s): back as before at the next boot", esp_err_to_name(e));
    ESP_LOGI(TAG, "radios set: Wi-Fi %s, Bluetooth %s", w ? "on" : "off", b ? "on" : "off");
    radio_apply();
}

int radio_wifi_on(void) { return wifi_on; }
int radio_bt_on(void) { return bt_on; }

uint16_t radio_info(uint8_t *a)
{
    size_t n = strnlen(ver, sizeof ver - 1);
    a[0] = wifi_on; a[1] = bt_on; a[2] = state;
    memcpy(a + 3, ver, n);
    return (uint16_t)(3 + n);
}
