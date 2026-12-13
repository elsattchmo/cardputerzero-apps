/* The board's own log, kept in RAM so cydscreen can fetch it over the main link (LOG_FETCH): no log cable needed. */
#include "logbuf.h"
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include "esp_log.h"
#include "freertos/FreeRTOS.h"

#include "esp_attr.h"
#include "esp_system.h"

#define LOGBUF_SIZE 16384
#define LOGBUF_MAGIC 0x4C4F4731u   /* "LOG1": the ring below survived a software reset (crash, watchdog, OTA) */
/* NOINIT: kept across a restart (not across power-off), so the lines before a crash can still be fetched */
static __NOINIT_ATTR char ring[LOGBUF_SIZE];
static __NOINIT_ATTR uint32_t total;   /* bytes ever written: the ring holds [total - LOGBUF_SIZE, total) */
static __NOINIT_ATTR uint32_t magic, boots;
static portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
static vprintf_like_t prev;

static int hook(const char *fmt, va_list ap)
{
    char line[256];
    va_list cp;
    va_copy(cp, ap);
    int n = vsnprintf(line, sizeof line, fmt, cp);
    va_end(cp);
    if (n > (int)sizeof line - 1) n = sizeof line - 1;
    portENTER_CRITICAL_SAFE(&mux);
    for (int i = 0; i < n; i++) ring[(total + i) % LOGBUF_SIZE] = line[i];
    total += n > 0 ? n : 0;
    portEXIT_CRITICAL_SAFE(&mux);
    return prev ? prev(fmt, ap) : n;
}

static const char *why(esp_reset_reason_t r)
{
    switch (r) {
    case ESP_RST_POWERON: return "power on"; case ESP_RST_SW: return "software restart"; case ESP_RST_PANIC: return "CRASH (panic)";
    case ESP_RST_INT_WDT: return "interrupt watchdog"; case ESP_RST_TASK_WDT: return "task watchdog"; case ESP_RST_WDT: return "watchdog";
    case ESP_RST_BROWNOUT: return "BROWNOUT (power dip)"; case ESP_RST_DEEPSLEEP: return "deep sleep wake"; case ESP_RST_EXT: return "reset pin";
    default: return "other";
    }
}

void logbuf_init(void)
{
    esp_reset_reason_t r = esp_reset_reason();
    if (magic != LOGBUF_MAGIC || r == ESP_RST_POWERON) { magic = LOGBUF_MAGIC; total = 0; boots = 0; }
    boots++;
    prev = esp_log_set_vprintf(hook);
    ESP_LOGW("logbuf", "---- boot %u since power-on: reset reason %d, %s ----", (unsigned)boots, (int)r, why(r));
}

size_t logbuf_read(uint32_t from, uint8_t *out, size_t max, uint32_t *start, uint32_t *end)
{
    portENTER_CRITICAL(&mux);
    uint32_t t = total, lo = t > LOGBUF_SIZE ? t - LOGBUF_SIZE : 0;
    if (from < lo) from = lo;
    if (from > t) from = t;
    size_t n = t - from < max ? t - from : max;
    for (size_t i = 0; i < n; i++) out[i] = (uint8_t)ring[(from + i) % LOGBUF_SIZE];
    portEXIT_CRITICAL(&mux);
    *start = from;
    *end = t;
    return n;
}
