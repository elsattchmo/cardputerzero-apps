/* Bluetooth LE through the ESP32-C6: NimBLE runs here on the P4, the C6's controller is reached over esp_hosted's HCI
 * (VHCI on the SDIO link; esp_hosted's examples/host_nimble_bleprph_host_only_vhci). The C6 task (c6ota.c) starts it
 * when the C6 is up and the Bluetooth switch on, and stops it before esp_hosted goes down. BLE_SCAN runs in NimBLE's
 * own task; blescan.c keeps the results and sends them. */
#include "cyd.h"
#include "cydproto.h"
#include "esp_hosted_misc.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/semphr.h"
#include "host/ble_gap.h"
#include "host/ble_hs.h"
#include "nimble/nimble_port.h"
#include "nimble/nimble_port_freertos.h"

static const char *TAG = "ble";
static int on, failed;           /* on: NimBLE and the C6's controller up (C6 task); failed: they didn't start */
static volatile int synced;      /* the host is in sync with the controller: scans may start */
static SemaphoreHandle_t lock;   /* a scan starts, or NimBLE stops: not both at once */

static void on_sync(void) { synced = 1; ESP_LOGI(TAG, "BLE ready"); }
static void on_reset(int reason) { synced = 0; ESP_LOGW(TAG, "BLE host reset (%d)", reason); blescan_end(); }

static void host_task(void *arg)
{
    (void)arg;
    nimble_port_run();   /* until nimble_port_stop */
    nimble_port_freertos_deinit();
}

static int gap_event(struct ble_gap_event *ev, void *arg)
{
    (void)arg;
    if (ev->type == BLE_GAP_EVENT_DISC) {
        const struct ble_gap_disc_desc *d = &ev->disc;
        uint8_t mac[6];
        for (int i = 0; i < 6; i++) mac[i] = d->addr.val[5 - i];   /* NimBLE keeps it least significant byte first */
        blescan_seen(mac, d->addr.type, d->rssi, d->data, d->length_data);
    } else if (ev->type == BLE_GAP_EVENT_DISC_COMPLETE) {
        ESP_LOGI(TAG, "scan done");
        blescan_end();
    }
    return 0;
}

static int scan(int link, uint16_t seconds)
{
    if (!on || !synced) return CYD_E_RANGE;   /* the Bluetooth switch off, or the C6 / NimBLE not up (yet) */
    if (blescan_begin(link)) return CYD_E_RANGE;   /* one at a time (cydproto has no "busy") */
    if (seconds < 1) seconds = 1;
    if (seconds > 30) seconds = 30;
    uint8_t own;
    struct ble_gap_disc_params p = { 0 };   /* active (scan requests: names in scan responses), the controller's
                                             * interval and window, every report (the strongest RSSI) */
    int rc = ble_hs_id_infer_auto(0, &own);
    if (!rc) rc = ble_gap_disc(own, seconds * 1000, &p, gap_event, NULL);
    if (rc) { ESP_LOGE(TAG, "scan didn't start (%d)", rc); blescan_cancel(); return CYD_E_RANGE; }
    ESP_LOGI(TAG, "scanning %u s", seconds);
    return 0;
}

int ble_cyd_scan(int link, uint16_t seconds)
{
    /* cyd's mtx is held here: never wait for NimBLE starting or stopping, refuse instead */
    if (!lock || xSemaphoreTake(lock, 0) != pdTRUE) return CYD_E_RANGE;
    int e = scan(link, seconds);
    xSemaphoreGive(lock);
    return e;
}

static void stop(void)
{
    synced = 0;
    nimble_port_stop();     /* waits for the host task: nothing feeds blescan.c after this */
    nimble_port_deinit();
    blescan_end();          /* a running scan answers with what it found */
    esp_hosted_bt_controller_disable();
    esp_hosted_bt_controller_deinit(false);
}

void ble_cyd_init(void) { lock = xSemaphoreCreateMutex(); }

void ble_cyd_scan_stop(void)   /* C6 task, SLEEP: a running scan ends (it answers with what it found); NimBLE and the
                               * C6's controller stay up, idle. No new one starts while asleep: a packet wakes it first */
{
    xSemaphoreTake(lock, portMAX_DELAY);
    if (on && blescan_running()) { ble_gap_disc_cancel(); blescan_end(); }
    xSemaphoreGive(lock);
}

void ble_cyd_radio(int want)
{
    if (!want) {
        if (on) {
            xSemaphoreTake(lock, portMAX_DELAY);
            stop(); on = 0;
            xSemaphoreGive(lock);
            ESP_LOGI(TAG, "Bluetooth off");
        }
        failed = 0;   /* the next switch on tries again */
        return;
    }
    if (on || failed) return;
    esp_err_t e = esp_hosted_bt_controller_init();
    if (e == ESP_OK) e = esp_hosted_bt_controller_enable();
    if (e != ESP_OK) {
        ESP_LOGE(TAG, "the C6's BLE controller didn't start: %s", esp_err_to_name(e));
        esp_hosted_bt_controller_deinit(false);
        failed = 1;
        return;
    }
    e = nimble_port_init();
    if (e != ESP_OK) {
        ESP_LOGE(TAG, "NimBLE didn't start: %s", esp_err_to_name(e));
        esp_hosted_bt_controller_disable();
        esp_hosted_bt_controller_deinit(false);
        failed = 1;
        return;
    }
    ble_hs_cfg.sync_cb = on_sync;
    ble_hs_cfg.reset_cb = on_reset;
    nimble_port_freertos_init(host_task);
    on = 1;
    ESP_LOGI(TAG, "Bluetooth on");
}

int ble_cyd_caps(void) { return !failed; }
