/* Data only. CN2 pin 1 (VIN) stays disconnected. */
#include "cyd.h"
#include "driver/uart.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"

#ifdef CONFIG_P4_GROVE_CN2
#include "soc/uart_pins.h"
#if CONFIG_ESP_CONSOLE_UART_NUM == 0
#error "CN2 requires a console separate from UART0"
#endif
#define PORT UART_NUM_0
#define TX_PIN U0TXD_GPIO_NUM
#define RX_PIN U0RXD_GPIO_NUM
_Static_assert(TX_PIN == 37 && RX_PIN == 38, "Check JC4880P443 CN2 routing");
#define SOCKET_NAME "CN2 UART0"
#else
#define SOCKET_NAME "JP1 UART2"
#define PORT UART_NUM_2
#define TX_PIN 31
#define RX_PIN 30
#endif
#define BAUD 1500000
static uint8_t chunk[2048];
static uint32_t speed = BAUD;

/* Called only by the receiver, after the HELLO reply at the old rate. */
void grove_uart_speed(uint32_t baud)
{
    if (baud != BAUD && baud != 2000000 && baud != 2500000 && baud != 3000000) return;
    if (baud != speed && uart_wait_tx_done(PORT, pdMS_TO_TICKS(100)) == ESP_OK &&
        uart_set_baudrate(PORT, baud) == ESP_OK) speed = baud;
}

static void receive(void *unused)
{
    (void)unused;
    cyd_link_up(CYD_L_UART);
    for (;;) {
        /* IDF waits for the entire requested length. Block only for the first byte,
         * then drain what is ready so short HELLO, PING and touch packets never stall. */
        if (uart_read_bytes(PORT, chunk, 1, pdMS_TO_TICKS(2500)) != 1) {
            /* The host pings once a second. Recover from a host restart, even
             * if the last frame was interrupted halfway through a packet. */
            grove_uart_speed(BAUD);
            continue;
        }
        int n = uart_read_bytes(PORT, chunk + 1, sizeof chunk - 1, 0);
        cyd_rx(CYD_L_UART, 0, chunk, 1 + (n > 0 ? n : 0));
    }
}

void grove_uart_reply(const uint8_t *p, size_t n)
{
    if (uart_write_bytes(PORT, p, n) != (int)n) ESP_LOGW("grove", "short UART reply");
}

void grove_uart_start(void)
{
    const uart_config_t config = {
        .baud_rate = BAUD, .data_bits = UART_DATA_8_BITS, .parity = UART_PARITY_DISABLE,
        .stop_bits = UART_STOP_BITS_1, .flow_ctrl = UART_HW_FLOWCTRL_DISABLE,
        .source_clk = UART_SCLK_DEFAULT
    };
    /* One unacknowledged packet at a time. Keep USB and Wi-Fi alive on allocation failure. */
    if (uart_driver_install(PORT, 32768, 2048, 0, NULL, 0) != ESP_OK) {
        ESP_LOGE("grove", "UART unavailable");
        return;
    }
    if (uart_param_config(PORT, &config) != ESP_OK ||
        uart_set_rx_full_threshold(PORT, 48) != ESP_OK ||
        uart_set_pin(PORT, TX_PIN, RX_PIN, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE) != ESP_OK ||
        /* cyd_rx decodes ZRECT inline. tinfl alone needs ~11 KB, as on USB and TCP. */
        xTaskCreate(receive, "grove_rx", 24576, NULL, 6, NULL) != pdPASS) {
        uart_driver_delete(PORT);
        ESP_LOGE("grove", "UART setup failed");
        return;
    }
    ESP_LOGI("grove", "%s %d baud", SOCKET_NAME, BAUD);
}
