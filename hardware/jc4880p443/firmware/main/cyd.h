/* cydproto on the ESP32-P4 board: the board is a cydscreen device ("CYD XL"), driven by the CardputerZero's
 * cydscreen service exactly like a CYD, plus what its CAPS reply advertises. Protocol: apps/cydscreen/firmware/src/cydproto.h */
#pragma once
#ifdef ESP_PLATFORM
#include "sdkconfig.h"
#endif
#include <stddef.h>
#include <stdint.h>

#define CYD_FW_VERSION "1.3.4"    /* the P4 board's own firmware line (cydscreen bundles it as p4/VERSION) */
#define CYD_L_USB 0
#define CYD_L_TCP 1
#define CYD_L_SPI 2
#ifdef CONFIG_P4_GROVE_UART
#define CYD_L_UART 2
#define CYD_LINKS 3
void grove_uart_start(void);
void grove_uart_speed(uint32_t baud);
void grove_uart_reply(const uint8_t *p, size_t n);
#elif defined(CONFIG_P4_SPI_VIDEO)
#define CYD_LINKS 3
void spi_video_start(void);
void spi_video_reply(const uint8_t *data, size_t size);
#else
#define CYD_LINKS 2
#endif

#ifdef CONFIG_P4_JP1_INPUTS
int jp1_ready(void);
uint64_t jp1_levels(void);
#endif
void cyd_init(void);
/* bytes from a transport, any chunking; bulk: USB bytes from the vendor bulk interface, not the CDC (replies go back
 * there). Returns the microseconds it waited for cyd's lock (the bulk throughput log) */
int64_t cyd_rx(int link, int bulk, const uint8_t *data, size_t n);
void cyd_link_up(int link);
void cyd_link_down(int link);
void cyd_usb_session(void);                            /* USB mount: a new host, CRC and the CDC until its HELLO */
void cyd_usb_line_state(void);                         /* the CDC's DTR/RTS changed: wakes it from SLEEP */
void cyd_flush(void);                                  /* the received picture onto the screen now (p4sim's dump) */
void cyd_tick(void);                                   /* ~10x a second: link timeouts, waiting screen, dimming */
void cyd_touch(uint8_t id, int down, int x, int y);    /* a finger, logical coordinates; down: 1 press/move, 0 release */
/* unasked packets from other modules (SCAN_RESULT) */
void cyd_send_unasked(int link, uint8_t type, const uint8_t *p, uint16_t len);

/* transports */
int  usb_cdc_start(void);
int  usb_cdc_send(const uint8_t *p, size_t n, int bulk);   /* bulk: on the vendor bulk interface, else the CDC */
int  wifi_tcp_send(const uint8_t *p, size_t n);

/* the ESP32-C6 (c6ota.c): the radio switches (NVS "cydradio"), its power, its esp_hosted firmware update at boot */
void radio_start(void);                                         /* after USB: brings the C6 up (or holds it) in its own task */
void radio_set(int wifi_on, int bt_on);                         /* RADIO: saved, then applied by the C6 task */
void radio_apply(void);                                         /* the C6 task applies the switches and the Wi-Fi network */
void radio_pause(void);                                         /* SLEEP: Wi-Fi stopped, BLE scans off; the C6 and esp_hosted
                                                                 * stay up, the switches kept */
void radio_resume(void);                                        /* awake: the saved switches again */
int  radio_wifi_on(void);
int  radio_bt_on(void);                                         /* the Bluetooth switch (the BLE code applies it) */
uint16_t radio_info(uint8_t *out);                              /* RADIO_INFO payload */

/* Bluetooth LE (through the ESP32-C6): NimBLE here, the C6's controller over esp_hosted's HCI (ble.c) */
void ble_cyd_init(void);                                        /* radio_start, before the C6 task */
void ble_cyd_radio(int on);                                     /* C6 task: on starts NimBLE (C6 up), off stops it */
int  ble_cyd_scan(int link, uint16_t seconds);                  /* BLE_SCAN: 0 or CYD_E_*; results come as BLE_RESULT */
int  ble_cyd_caps(void);                                        /* CAPS BLE_SCAN: unless the BLE stack failed to start */
void ble_cyd_scan_stop(void);                                   /* C6 task, SLEEP: a running scan ends */
/* a scan's results (blescan.c): each MAC once, at most BLESCAN_MAX, sent as BLE_RESULTs then BLE_DONE at its end */
#define BLESCAN_MAX 200
int  blescan_begin(int link);                                   /* -1: one is running */
void blescan_cancel(void);                                      /* it didn't start */
int  blescan_running(void);
void blescan_seen(const uint8_t mac[6], uint8_t addr_type, int8_t rssi, const uint8_t *ad, uint8_t ad_len);
void blescan_end(void);                                         /* sends the results; once per scan */

/* the microSD card (sd.c): mounted here, the host's USB drive (MSC), or off */
void sd_start(void);                                            /* before radio_start: the saved mode, applied in sd's task */
int  sd_caps(void);                                             /* CAPS SD: unless SD support failed to start */
uint16_t sd_info(uint8_t *out);                                 /* SD_INFO payload (at most 49 bytes) */
void sd_get(int link);                                          /* SD_GET: re-probe; a change comes as SD_INFO */
void sd_mode(int link, int mode);                               /* SD_MODE (CYD_SD_MODE_*): saved; a change comes as SD_INFO */
void sd_bus_lock(void);                                         /* esp_hosted's SDIO init/deinit: no SD card access meanwhile */
void sd_bus_unlock(void);

/* Wi-Fi (through the ESP32-C6), cydproto's WIFI_SET / WIFI_GET / SCAN */
void wifi_cyd_init(void);                                       /* loads the saved network */
void wifi_cyd_sample(void);
void wifi_cyd_radio(int on);                                    /* C6 task: on joins the saved network unless kept off;
                                                                 * off drops the TCP link, stops and deinits esp_wifi */
void wifi_cyd_hold(int held);                                   /* C6 task, SLEEP: the station stopped (esp_wifi kept), then
                                                                 * started again */
int  wifi_cyd_set(const uint8_t *p, uint16_t len);              /* WIFI_SET payload; 0 or CYD_E_* */
uint16_t wifi_cyd_info(uint8_t *out);                           /* WIFI_INFO payload */
int  wifi_cyd_scan(int link, uint16_t ms_per_channel);          /* 0 or CYD_E_*; results come as SCAN_RESULT */
