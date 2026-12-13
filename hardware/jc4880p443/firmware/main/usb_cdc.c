/* The high-speed USB-C port as a CDC-ACM serial port (303a:82aa): on the CardputerZero it is /dev/ttyACM*, so cydscreen's
 * serial link works unchanged, at USB 2.0 High Speed instead of a CYD's ~2 Mbaud CH340. The baud rate the host sets
 * means nothing here. Beside it, interface 2 "cydscreen bulk" (vendor class, bulk EP 0x03 OUT / 0x83 IN) carries the
 * same cydproto ~4x faster (CYD_F_BULK); both feed link CYD_L_USB, and cyd.c sends replies back on the one that spoke.
 * Interface 3 (firmware 1.1.9) is a USB mass-storage drive: the microSD card while it is shared (sd.c), otherwise
 * "medium not present". It comes after the vendor interface so interface 2 and its endpoints stay where they were. */
#include "cyd.h"
#include "cydproto.h"
#include "esp_log.h"
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_timer.h"
#include "esp_system.h"
#include "esp_private/periph_ctrl.h"
#include "hal/usb_utmi_ll.h"
#include "tinyusb.h"
#include "tusb_cdc_acm.h"
#include "device/usbd_pvt.h"   /* usbd_edpt_claim/xfer: the OUT transfers go into usb_cdc.c's own ring */

static const char *TAG = "usb";
#define CZ_USB_VID 0x303A
#define CZ_USB_PID 0x82AA   /* development only: request a real PID from Espressif before shipping */

static const tusb_desc_device_t dev_desc = {
    .bLength = sizeof(tusb_desc_device_t), .bDescriptorType = TUSB_DESC_DEVICE, .bcdUSB = 0x0200,
    .bDeviceClass = TUSB_CLASS_MISC, .bDeviceSubClass = MISC_SUBCLASS_COMMON, .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE, .idVendor = CZ_USB_VID, .idProduct = CZ_USB_PID, .bcdDevice = 0x0100,
    .iManufacturer = 1, .iProduct = 2, .iSerialNumber = 3, .bNumConfigurations = 1,
};
static const tusb_desc_device_qualifier_t qual_desc = {   /* tinyusb wants it on the high-speed port */
    .bLength = sizeof(tusb_desc_device_qualifier_t), .bDescriptorType = TUSB_DESC_DEVICE_QUALIFIER, .bcdUSB = 0x0200,
    .bDeviceClass = TUSB_CLASS_MISC, .bDeviceSubClass = MISC_SUBCLASS_COMMON, .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE, .bNumConfigurations = 1, .bReserved = 0,
};
static const char *strings[] = { (const char[]){ 0x09, 0x04 }, "Cardputer-Zero-Fun", "cydscreen P4 board", "000001", "cydscreen link",
                               "cydscreen bulk", "cydscreen microSD" };

/* Our own configuration (esp_tinyusb's default puts MSC before the vendor interface, which would move it): CDC 0-1
 * (EPs 0x81, 0x02/0x82), vendor 2 (0x03/0x83, cydscreen's UsbBulk assumes them), MSC 3 (0x04/0x84) */
#define BULK_EP_OUT 0x03
#define CFG_LEN (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN + TUD_VENDOR_DESC_LEN + TUD_MSC_DESC_LEN)
#define CFG_DESC(mps) \
    TUD_CONFIG_DESCRIPTOR(1, 4, 0, CFG_LEN, TUSB_DESC_CONFIG_ATT_REMOTE_WAKEUP, 100), \
    TUD_CDC_DESCRIPTOR(0, 4, 0x81, 8, 0x02, 0x82, mps), \
    TUD_VENDOR_DESCRIPTOR(2, 5, BULK_EP_OUT, 0x80 | BULK_EP_OUT, mps), \
    TUD_MSC_DESCRIPTOR(3, 6, 0x04, 0x84, mps)
static const uint8_t cfg_fs[] = { CFG_DESC(64) }, cfg_hs[] = { CFG_DESC(512) };
#if CFG_TUD_VENDOR != 1 || CFG_TUD_CDC != 1 || CFG_TUD_MSC != 1
#error "the descriptor above is for one CDC, one vendor and one MSC interface"
#endif

static int mounted;
static void bulk_drop(void);
static void bulk_arm(void *arg);
void tud_mount_cb(void) { mounted = 1; cyd_usb_session(); cyd_link_up(CYD_L_USB); bulk_drop(); bulk_arm(NULL); ESP_LOGI(TAG, "mounted"); }
void tud_umount_cb(void) { mounted = 0; bulk_drop(); cyd_link_down(CYD_L_USB); ESP_LOGI(TAG, "unmounted"); }
void tud_suspend_cb(bool rw) { (void)rw; mounted = 0; cyd_link_down(CYD_L_USB); }
void tud_resume_cb(void) { mounted = 1; cyd_link_up(CYD_L_USB); }

static void on_rx(int itf, cdcacm_event_t *ev)
{
    (void)ev;
    static uint8_t buf[CONFIG_TINYUSB_CDC_RX_BUFSIZE];
    size_t n = 0;
    while (tinyusb_cdcacm_read(itf, buf, sizeof buf, &n) == ESP_OK && n) cyd_rx(CYD_L_USB, 0, buf, n);
}

static void on_line_state(int itf, cdcacm_event_t *ev) { (void)itf; (void)ev; cyd_usb_line_state(); }   /* wakes SLEEP */

/* Bulk OUT: a ring of transfer buffers, so the host's next 16 KB lands while bulk_task parses the last one (with one
 * buffer the bus idled during every parse: firmware 1.0.6 took ~14.5 MB/s of the link's 43.7). bulk_task feeds the
 * completed buffers to cydproto in order, in its own task because the replies it sends can only go once TinyUSB's
 * task has seen the previous IN transfer finish. Only TinyUSB's task arms transfers (bulk_arm: at each completion,
 * at mount, and deferred to it by bulk_task when it frees a buffer), so a bus reset never races an arm. armed, done
 * and skip change only there, parsed only in bulk_task; both tasks are pinned to one core. A buffer is never re-armed
 * while it is queued or being parsed: at most BULK_RING are in use from the oldest unparsed to the armed one. */
#define BULK_XFER 16384    /* one OUT transfer, 32 packets: a short packet or ZLP ends it early (RX_NEED_ZLP) */
#define BULK_RING 3        /* one being parsed, one queued, one filling */
static uint8_t ring[BULK_RING][BULK_XFER] __attribute__((aligned(CONFIG_CACHE_L1_CACHE_LINE_SIZE)));   /* internal RAM: DMA */
static volatile uint16_t ring_n[BULK_RING];
static volatile uint32_t armed, done, skip, parsed;   /* counts (slot = count % BULK_RING); before skip: dropped */
static volatile uint32_t stalls;   /* transfers that completed with no free buffer to arm next: the parser held the bus */
static TaskHandle_t bulk_tsk;

static void bulk_arm(void *arg)   /* TinyUSB's task: the next OUT transfer, if none is armed and a buffer is free */
{
    (void)arg;
    if (armed == done && armed - parsed < BULK_RING && tud_vendor_mounted() && usbd_edpt_claim(0, BULK_EP_OUT) &&
        usbd_edpt_xfer(0, BULK_EP_OUT, ring[armed % BULK_RING], BULK_XFER, false))   /* rhport: usbd uses its own */
        armed++;
}

static void bulk_drop(void)   /* mount or unmount: a reset took the armed transfer, and what is queued is stale */
{
    armed = skip = done;
    xTaskNotifyGive(bulk_tsk);   /* bulk_task skips them (after the buffer it may be parsing) */
}

void tud_vendor_rx_cb(uint8_t idx, const uint8_t *buf, uint16_t n)
{
    (void)idx; (void)buf;   /* buf is the vendor class's own buffer, unused: the data is in the slot bulk_arm gave */
    if (armed == done) return;   /* not a transfer of ours */
    ring_n[done % BULK_RING] = n;
    done++;
    bulk_arm(NULL);
    if (armed == done) stalls++;
    xTaskNotifyGive(bulk_tsk);
}

static void bulk_task(void *arg)
{
    (void)arg;
    int64_t win = 0, last = 0, busy = 0, wait = 0;   /* the throughput log: window start, last parse end, us in cyd_rx, of them waiting for its lock */
    uint32_t bytes = 0, bufs = 0, stalls0 = 0;
    for (;;) {
        uint32_t d = done, sk = skip;   /* done first: skip never passes it */
        if ((int32_t)(sk - parsed) > 0) { parsed = sk; usbd_defer_func(bulk_arm, NULL, false); }
        uint32_t i = parsed;
        if ((int32_t)(d - i) <= 0) { ulTaskNotifyTake(pdTRUE, portMAX_DELAY); continue; }
        uint16_t n = ring_n[i % BULK_RING];
        int64_t t0 = esp_timer_get_time();
        int64_t w = n ? cyd_rx(CYD_L_USB, 1, ring[i % BULK_RING], n) : 0;
        int64_t t1 = esp_timer_get_time();
        parsed = i + 1;
        usbd_defer_func(bulk_arm, NULL, false);   /* the next transfer, if the ring was full */
        if (t0 - last > 100000) { win = t0; bytes = bufs = 0; busy = wait = 0; stalls0 = stalls; }   /* data flows again */
        last = t1; bytes += n; bufs++; busy += t1 - t0; wait += w;
        if (t1 - win >= 1000000) {   /* bytes per us = MB/s */
            int64_t us = t1 - win;
            ESP_LOGI(TAG, "bulk in: %d.%d MB/s, %u transfers, %d%% of the time in cyd_rx (%d%% waiting for its lock, %d%% "
                     "parsing and drawing), %u found the ring full", (int)(bytes / us), (int)((int64_t)bytes * 10 / us % 10),
                     (unsigned)bufs, (int)(busy * 100 / us), (int)(wait * 100 / us), (int)((busy - wait) * 100 / us),
                     (unsigned)(stalls - stalls0));
            win = t1; bytes = bufs = 0; busy = wait = 0; stalls0 = stalls;
        }
    }
}

/* Bulk IN, unbuffered: one transfer of up to CFG_TUD_VENDOR_TX_EPSIZE at a time, and a zero-length packet after a
 * send that ends on a packet boundary so the host's read returns. Gives up after ~0.5 s of no progress, as the CDC. */
static int bulk_send(const uint8_t *p, size_t n)
{
    uint32_t mps = tud_speed_get() == TUSB_SPEED_HIGH ? 512 : 64;
    int zlp = 0;
    int64_t t = esp_timer_get_time();
    while ((n || zlp) && mounted) {
        if (!tud_vendor_write_available()) {   /* the previous transfer is still going (or the interface is closed) */
            if (esp_timer_get_time() - t > 500000) return -1;
            vTaskDelay(1);
            continue;
        }
        uint32_t w = tud_vendor_write(p, n);   /* n == 0: the zero-length packet */
        if (!n) { zlp = 0; continue; }   /* a failed ZLP is not retried: only a claim race fails it, and txmtx rules that out */
        if (w) { p += w; n -= w; zlp = !n && w % mps == 0; t = esp_timer_get_time(); }
    }
    return n || zlp ? -1 : 0;
}

int usb_cdc_send(const uint8_t *p, size_t n, int bulk)
{
    if (bulk) return bulk_send(p, n);
    int spins = 0;
    while (n && mounted) {
        size_t w = tinyusb_cdcacm_write_queue(TINYUSB_CDC_ACM_0, p, n);
        p += w; n -= w;
        tinyusb_cdcacm_write_flush(TINYUSB_CDC_ACM_0, w ? 0 : pdMS_TO_TICKS(10));
        if (!w && ++spins > 50) return -1;   /* host not reading for ~0.5 s */
    }
    return n ? -1 : 0;
}

/* Before every esp_restart (OTA_END, the C6's recovery, any other: a shutdown handler): the host sees the board go, then
 * the UTMI PHY and the DWC HS controller are reset. After a plain software restart (1.2.2's OTA) the high-speed port
 * stayed stuck, the host's descriptor reads failing (-110/-71) until a power cycle. Not on a panic (no handlers run) */
static void usb_detach(void)
{
    tud_disconnect();
    vTaskDelay(pdMS_TO_TICKS(300));   /* long enough for the host to see the detach */
    PERIPH_RCC_ATOMIC() { usb_utmi_ll_reset_register(); }
    ESP_LOGI(TAG, "USB detached before restart");
}

int usb_cdc_start(void)
{
    tinyusb_config_t c = {
        .device_descriptor = &dev_desc, .string_descriptor = strings, .string_descriptor_count = sizeof strings / sizeof strings[0],
        .external_phy = false, .qualifier_descriptor = &qual_desc, .fs_configuration_descriptor = cfg_fs,
        .hs_configuration_descriptor = cfg_hs,
    };
    xTaskCreatePinnedToCore(bulk_task, "usb_bulk", CONFIG_TINYUSB_TASK_STACK_SIZE, NULL, CONFIG_TINYUSB_TASK_PRIORITY, &bulk_tsk,
                            CONFIG_TINYUSB_TASK_AFFINITY);   /* cyd_rx needs what TinyUSB's task has for the CDC */
    esp_err_t e = tinyusb_driver_install(&c);
    if (e) { ESP_LOGE(TAG, "tinyusb install: %s", esp_err_to_name(e)); return -1; }
    esp_register_shutdown_handler(usb_detach);
    tinyusb_config_cdcacm_t acm = { .usb_dev = TINYUSB_USBDEV_0, .cdc_port = TINYUSB_CDC_ACM_0, .callback_rx = on_rx,
                                  .callback_line_state_changed = on_line_state };
    e = tusb_cdc_acm_init(&acm);
    if (e) { ESP_LOGE(TAG, "CDC-ACM init: %s", esp_err_to_name(e)); return -1; }
    return 0;
}
