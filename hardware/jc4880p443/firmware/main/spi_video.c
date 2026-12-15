/* SPI2 slave. One CS assertion = 256..4096 bytes in multiples of four.
 * Both directions carry "P4", little endian payload length, then cydproto
 * bytes (including their original CRC). Host polls for delayed replies. */
#include "cyd.h"
#include "driver/gpio.h"
#include "driver/spi_slave.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/stream_buffer.h"
#include "freertos/task.h"

enum { READY = 32, BLOCK = 4096, POLL = 256 };
static DMA_ATTR uint8_t rx[BLOCK], tx[BLOCK];
static StreamBufferHandle_t replies;

static void armed(spi_slave_transaction_t *t) { (void)t; gpio_set_level(READY, 1); }
static void done(spi_slave_transaction_t *t) { (void)t; gpio_set_level(READY, 0); }

/* cyd's txmtx serializes producers. Never stall USB on an absent SPI host. */
void spi_video_reply(const uint8_t *p, size_t n)
{
    if (replies && xStreamBufferSpacesAvailable(replies) >= n)
        xStreamBufferSend(replies, p, n, 0);
    else ESP_LOGW("spi_video", "reply queue full, packet dropped");
}

static void worker(void *arg)
{
    (void)arg;
    cyd_link_up(CYD_L_SPI);
    for (;;) {
        size_t count = xStreamBufferReceive(replies, tx + 4, POLL - 4, 0);
        tx[0] = 'P'; tx[1] = '4'; tx[2] = count; tx[3] = 0;
        spi_slave_transaction_t t = {
            .length = BLOCK * 8, .rx_buffer = rx, .tx_buffer = tx
        };
        ESP_ERROR_CHECK(spi_slave_transmit(SPI2_HOST, &t, portMAX_DELAY));
        size_t n = rx[2] | ((size_t)rx[3] << 8);
        if (t.trans_len < POLL * 8 || t.trans_len % 32 || rx[0] != 'P' ||
            rx[1] != '4' || n > t.trans_len / 8 - 4) {
            cyd_link_up(CYD_L_SPI);  /* reset partial parser */
            continue;
        }
        if (n) cyd_rx(CYD_L_SPI, 0, rx + 4, n);
    }
}

void spi_video_start(void)
{
    spi_bus_config_t bus = {
        .mosi_io_num = 29, .miso_io_num = 30, .sclk_io_num = 28,
        .quadwp_io_num = -1, .quadhd_io_num = -1, .max_transfer_sz = BLOCK
    };
    spi_slave_interface_config_t dev = {
        .spics_io_num = 31, .mode = 1, .queue_size = 1,
        .post_setup_cb = armed, .post_trans_cb = done
    };
    replies = xStreamBufferCreate(8192, 1);
    ESP_ERROR_CHECK(replies ? ESP_OK : ESP_ERR_NO_MEM);
    ESP_ERROR_CHECK(gpio_set_direction(READY, GPIO_MODE_OUTPUT));
    ESP_ERROR_CHECK(gpio_set_level(READY, 0));
    ESP_ERROR_CHECK(spi_slave_initialize(SPI2_HOST, &bus, &dev, SPI_DMA_CH_AUTO));
    BaseType_t ok = xTaskCreate(worker, "spi_video", 8192, NULL, 6, NULL);
    ESP_ERROR_CHECK(ok == pdPASS ? ESP_OK : ESP_ERR_NO_MEM);
}
