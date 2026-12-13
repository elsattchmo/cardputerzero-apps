/* The GUITION JC4880P443 (ESP32-P4, 4.3" 800x480 touch) as a cydscreen device: the CardputerZero's cydscreen service
 * drives it as it drives a CYD, over the high-speed USB-C (CDC-ACM) or Wi-Fi (through the ESP32-C6). */
#include "board.h"
#include "cyd.h"
#include "display.h"
#include "power.h"
#include "touch.h"
#include "esp_log.h"
#include "logbuf.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "nvs_flash.h"

static const char *TAG = "main";

void app_main(void)
{
    logbuf_init();   /* the log over the main link (LOG_FETCH) */
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) { nvs_flash_erase(); nvs_flash_init(); }
    i2c_master_bus_handle_t i2c = power_init();
    display_init();   /* fades up from dark to the boot level (dim) */
    cyd_init();       /* "Waiting for the CardputerZero..." and the key bar */
    if (touch_init(i2c) != ESP_OK) ESP_LOGW(TAG, "continuing without touch");
    sd_start();       /* before USB (its MSC interface) and the C6 (esp_hosted shares the SDMMC host) */
    usb_cdc_start();
    radio_start();    /* the C6 in its own task: up (updated if older) when a radio is on, else held in reset */
    ESP_LOGI(TAG, "cydscreen P4 firmware %s ready: high-speed USB-C to the CardputerZero", CYD_FW_VERSION);
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(100));
        cyd_tick();
    }
}
