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

#ifdef CONFIG_P4_JP1_INPUTS
#include <stdbool.h>
#include "driver/gpio.h"
#include "jp1.h"

static bool inputs_ok;
int jp1_ready(void) { return inputs_ok; }
static int read_input(int pin) { return gpio_get_level((gpio_num_t)pin); }
uint64_t jp1_levels(void) { return jp1_sample(read_input); }

static void log_inputs(void)
{
    static uint64_t previous;
    static bool first = true;
    uint64_t now = jp1_sample(read_input);
    for (size_t i = 0; i < JP1_COUNT; ++i) {
        int pin = jp1_inputs[i].gpio;
        uint64_t bit = UINT64_C(1) << pin;
        if (first || ((now ^ previous) & bit))
            ESP_LOGI(TAG, "JP1-%d GPIO%d %s", jp1_inputs[i].contact, pin,
                     (now & bit) ? "HIGH" : "LOW");
    }
    previous = now;
    first = false;
}
#endif

void app_main(void)
{
    logbuf_init();   /* the log over the main link (LOG_FETCH) */
    esp_err_t e = nvs_flash_init();
    if (e == ESP_ERR_NVS_NO_FREE_PAGES || e == ESP_ERR_NVS_NEW_VERSION_FOUND) { nvs_flash_erase(); nvs_flash_init(); }
    i2c_master_bus_handle_t i2c = power_init();
    display_init();   /* fades up from dark to the boot level (dim) */
    cyd_init();       /* "Waiting for the CardputerZero..." and the key bar */
    if (touch_init(i2c) != ESP_OK) ESP_LOGW(TAG, "continuing without touch");
#ifdef CONFIG_P4_JP1_INPUTS
    const gpio_config_t inputs = {
        .pin_bit_mask = jp1_mask(), .mode = GPIO_MODE_INPUT,
        .pull_up_en = GPIO_PULLUP_ENABLE, .pull_down_en = GPIO_PULLDOWN_DISABLE,
        .intr_type = GPIO_INTR_DISABLE
    };
    inputs_ok = gpio_config(&inputs) == ESP_OK;
    if (!inputs_ok) ESP_LOGE(TAG, "JP1 input setup failed");
#endif
    sd_start();       /* before USB (its MSC interface) and the C6 (esp_hosted shares the SDMMC host) */
#ifdef CONFIG_P4_GROVE_UART
    grove_uart_start();
#endif
    usb_cdc_start();
#ifdef CONFIG_P4_SPI_VIDEO
    spi_video_start();
#endif
    radio_start();    /* the C6 in its own task: up (updated if older) when a radio is on, else held in reset */
    ESP_LOGI(TAG, "cydscreen P4 firmware %s ready: high-speed USB-C to the CardputerZero", CYD_FW_VERSION);
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(100));
        cyd_tick();
#ifdef CONFIG_P4_JP1_INPUTS
        if (inputs_ok) log_inputs();
#endif
    }
}
