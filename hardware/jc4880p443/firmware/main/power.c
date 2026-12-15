#include "power.h"
#include <stdio.h>
#include <string.h>
#include "board.h"
#include "panel_types.h"
#include "display.h"
#include "driver/gpio.h"
#include "esp_adc/adc_oneshot.h"
#include "esp_adc/adc_cali.h"
#include "esp_adc/adc_cali_scheme.h"
#include "esp_log.h"
#include "esp_pm.h"
#include "esp_timer.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

static const char *TAG = "power";
static adc_oneshot_unit_handle_t adc;
static adc_cali_handle_t cali;
static int mode = PANEL_PWR_ACTIVE, saved_bl = 80, auto_dimmed;
static uint8_t bl_target = POWER_BOOT_BL;
static int64_t unlinked_since;
static int unlinked_dim;

static void bl_apply(uint8_t level)
{
    int pct = (level * 100 + 254) / 255;
    int now = display_backlight_get(), delta = pct > now ? pct - now : now - pct;
    display_backlight(pct, delta * 255 / 100 + 1);   /* ~1 level per ms, as the CYD fades; 0 is what darkens
                                                      * the panel (its esp_lcd driver has no display off) */
}

void power_backlight(uint8_t level)
{
    bl_target = level;
    unlinked_dim = 0;
    bl_apply(level);
}

uint8_t power_backlight_level(void) { return bl_target; }

void power_link_tick(int linked)
{
    int64_t now = esp_timer_get_time() / 1000;
    if (linked) {
        unlinked_since = 0;
        if (unlinked_dim) { unlinked_dim = 0; bl_apply(bl_target); }
        return;
    }
    if (!unlinked_since) unlinked_since = now;
    if (!unlinked_dim && now - unlinked_since > POWER_UNLINKED_MS && bl_target > POWER_UNLINKED_BL) {
        unlinked_dim = 1;
        bl_apply(POWER_UNLINKED_BL);
    }
}

i2c_master_bus_handle_t power_init(void)
{
    gpio_config_t g = { .pin_bit_mask = 1ULL << PIN_AMP_EN, .mode = GPIO_MODE_OUTPUT };
    gpio_config(&g);
    gpio_set_level(PIN_AMP_EN, 0);   /* speaker amp off: saves a few mA */

    adc_oneshot_unit_init_cfg_t uc = { .unit_id = ADC_UNIT_2 };
    if (adc_oneshot_new_unit(&uc, &adc) == ESP_OK) {
        adc_oneshot_chan_cfg_t cc = { .atten = ADC_ATTEN_DB_12, .bitwidth = ADC_BITWIDTH_DEFAULT };
        adc_oneshot_config_channel(adc, ADC_CHANNEL_4, &cc);   /* GPIO53 (?) verify ADC2_CH4 mapping */
        adc_cali_curve_fitting_config_t cf = { .unit_id = ADC_UNIT_2, .chan = ADC_CHANNEL_4, .atten = ADC_ATTEN_DB_12, .bitwidth = ADC_BITWIDTH_DEFAULT };
        if (adc_cali_create_scheme_curve_fitting(&cf, &cali) != ESP_OK) cali = NULL;
    }

    i2c_master_bus_handle_t bus = NULL;
    i2c_master_bus_config_t bc = { .i2c_port = 0, .sda_io_num = PIN_I2C_SDA, .scl_io_num = PIN_I2C_SCL, .clk_source = I2C_CLK_SRC_DEFAULT, .glitch_ignore_cnt = 7 };
    ESP_ERROR_CHECK(i2c_new_master_bus(&bc, &bus));
    char found[160] = "";   /* touch 0x5D/0x14, codec 0x18, camera 0x36; 0x75 = an IP5306 with I2C (charger control) */
    for (uint8_t a = 0x08; a < 0x78; a++)
        if (i2c_master_probe(bus, a, 20) == ESP_OK) snprintf(found + strlen(found), sizeof found - strlen(found), " 0x%02X", a);
    ESP_LOGI(TAG, "i2c devices:%s", found[0] ? found : " none");
    i2c_master_dev_handle_t ip = NULL;
    i2c_device_config_t dc = { .dev_addr_length = I2C_ADDR_BIT_LEN_7, .device_address = 0x75, .scl_speed_hz = 100000 };
    if (strstr(found, "0x75") && i2c_master_bus_add_device(bus, &dc, &ip) == ESP_OK) {
        static const uint8_t regs[] = { 0x00, 0x01, 0x02, 0x20, 0x21, 0x22, 0x23, 0x24, 0x70, 0x71, 0x72, 0x77, 0x78 };
        char dump[160] = "";
        for (unsigned i = 0; i < sizeof regs; i++) {
            uint8_t v = 0xFF;
            i2c_master_transmit_receive(ip, &regs[i], 1, &v, 1, 50);
            snprintf(dump + strlen(dump), sizeof dump - strlen(dump), " %02X=%02X", regs[i], v);
        }
        ESP_LOGI(TAG, "IP5306 (I2C) registers:%s", dump);
        i2c_master_bus_rm_device(ip);
    } else {
        ESP_LOGI(TAG, "no IP5306 at 0x75: a plain IP5306 (no charger control) or none");
    }
    ESP_LOGI(TAG, "battery %u mV", power_battery_mv());
    /* the CPU scales 400 -> 40 MHz by itself when idle (drivers hold it up while they work); no light sleep while a
     * USB host may talk to us. The CYD steps to 80 MHz after 2 s idle; this goes lower and sooner. */
    esp_pm_config_t pc = { .max_freq_mhz = 400, .min_freq_mhz = 40, .light_sleep_enable = false };
    if (esp_pm_configure(&pc) != ESP_OK) ESP_LOGW(TAG, "dynamic CPU frequency not available");
    return bus;
}

uint16_t power_battery_mv(void)
{
    int raw = 0, mv = 0;
    if (!adc || adc_oneshot_read(adc, ADC_CHANNEL_4, &raw) != ESP_OK) return 0;
    if (cali) adc_cali_raw_to_voltage(cali, raw, &mv); else mv = raw * 3300 / 4095;
    return (uint16_t)(mv * BAT_DIVIDER_X1000 / 1000);
}

uint8_t power_battery_pct(void)
{
    int mv = power_battery_mv();
    if (!mv) return 255;
    /* NOTE: reads ~4.2 V with no cell fitted, so 100% may mean "on USB, no battery" */
    int pct = (mv - 3300) * 100 / (4150 - 3300);
    return (uint8_t)(pct < 0 ? 0 : pct > 100 ? 100 : pct);
}

static void pm(int light_sleep)
{
    esp_pm_config_t c = { .max_freq_mhz = 400, .min_freq_mhz = 40, .light_sleep_enable = light_sleep };
    if (esp_pm_configure(&c) != ESP_OK) ESP_LOGW(TAG, "pm configure failed");
}

void power_set_mode(int m)
{
    if (m == mode) return;
    if (mode == PANEL_PWR_ACTIVE) saved_bl = display_backlight_get() ? display_backlight_get() : saved_bl;
    switch (m) {
    case PANEL_PWR_ACTIVE:     display_backlight(saved_bl, 200); pm(0); break;
    case PANEL_PWR_DIM:        display_backlight(saved_bl / 4 + 1, 500); pm(0); break;
    case PANEL_PWR_SCREEN_OFF: display_backlight(0, 200); pm(0); break;
    case PANEL_PWR_SLEEP:      display_backlight(0, 0); pm(1); break;   /* TODO(phase 5): confirm USB stays alive */
    default: return;
    }
    mode = m; auto_dimmed = 0;
    ESP_LOGI(TAG, "power mode %d", m);
}
int power_mode(void) { return mode; }

void power_idle_tick(uint32_t idle_ms)
{
    if (mode == PANEL_PWR_ACTIVE && idle_ms > 60000) { power_set_mode(PANEL_PWR_DIM); auto_dimmed = 1; }
    else if (auto_dimmed && mode == PANEL_PWR_DIM && idle_ms < 1000) power_set_mode(PANEL_PWR_ACTIVE);
}
