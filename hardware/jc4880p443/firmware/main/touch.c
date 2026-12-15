#include "touch.h"
#include "board.h"
#include "display.h"
#include "cyd.h"
#include "panel_types.h"
#include <string.h>
#include "esp_lcd_touch_gt911.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "touch";
static esp_lcd_touch_handle_t tp;

static void touch_task(void *arg)
{
    (void)arg;
    panel_point prev[PANEL_MAX_TOUCH]; int prev_n = 0;
    for (;;) {
        vTaskDelay(pdMS_TO_TICKS(10));   /* 100 Hz poll; TODO(phase 5): wait on the INT pin instead */
        if (esp_lcd_touch_read_data(tp) != ESP_OK) continue;
        esp_lcd_touch_point_data_t pts[PANEL_MAX_TOUCH];
        uint8_t n = 0;
        if (esp_lcd_touch_get_data(tp, pts, &n, PANEL_MAX_TOUCH) != ESP_OK) n = 0;
        panel_touch t = { 0 };
        panel_point cur[PANEL_MAX_TOUCH];
        for (int i = 0; i < n; i++) {
            int lx, ly, was = 0;
            display_phys_to_logical(pts[i].x, pts[i].y, &lx, &ly);
            for (int j = 0; j < prev_n; j++) was |= prev[j].id == pts[i].track_id;
            cur[i] = (panel_point){ pts[i].track_id, was ? PANEL_TOUCH_MOVE : PANEL_TOUCH_DOWN, (uint16_t)lx, (uint16_t)ly };
            int same = 0;
            for (int j = 0; j < prev_n; j++) same |= prev[j].id == cur[i].id && prev[j].x == cur[i].x && prev[j].y == cur[i].y;
            if (!same) t.p[t.n++] = cur[i];
        }
        for (int j = 0; j < prev_n && t.n < PANEL_MAX_TOUCH; j++) {   /* fingers that lifted */
            int still = 0;
            for (int i = 0; i < n; i++) still |= cur[i].id == prev[j].id;
            if (!still) { panel_point p = prev[j]; p.state = PANEL_TOUCH_UP; t.p[t.n++] = p; }
        }
        for (int i = 0; i < t.n; i++) cyd_touch(t.p[i].id, t.p[i].state != PANEL_TOUCH_UP, t.p[i].x, t.p[i].y);
        for (int i = 0; i < n; i++) prev[i] = cur[i];
        prev_n = n;
    }
}

esp_err_t touch_init(i2c_master_bus_handle_t bus)
{
    esp_lcd_panel_io_handle_t io;
    esp_lcd_panel_io_i2c_config_t ic = ESP_LCD_TOUCH_IO_I2C_GT911_CONFIG();
    ic.scl_speed_hz = 400000;
    esp_err_t err = esp_lcd_new_panel_io_i2c(bus, &ic, &io);
    if (err) return err;
    esp_lcd_touch_config_t tc = {
        .x_max = PANEL_W, .y_max = PANEL_H, /* no reset/INT handshake: the chip already answers on 0x5D, and the reset line is unsure (22? 3?) */
        .rst_gpio_num = GPIO_NUM_NC, .int_gpio_num = GPIO_NUM_NC,
        .levels = { .reset = 0, .interrupt = 0 },
    };
    err = esp_lcd_touch_new_i2c_gt911(io, &tc, &tp);
    if (err) { ESP_LOGE(TAG, "GT911 not found (%s)", esp_err_to_name(err)); return err; }
    xTaskCreate(touch_task, "touch", 4096, NULL, 5, NULL);
    ESP_LOGI(TAG, "GT911 ready");
    return ESP_OK;
}
