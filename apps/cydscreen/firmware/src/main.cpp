/*
 * cydscreen firmware: a Cheap Yellow Display (ESP32-2432S028) as a second screen for the CardputerZero.
 *
 * The CYD shows whatever the host (host/cydscreen.py) draws, in 320x240 landscape: the CardputerZero's 320x170
 * screen at the top, a status line, and a row of touch keys at the bottom (Esc, arrows, OK) that go back to the
 * host as key presses.
 *
 * Two links, both always listening; replies go back the way the packet came and keys go to the link that said
 * HELLO last:
 *   USB    the board's USB serial chip (UART0)
 *   Grove  UART2 on connector CN1: IO27 and IO22, wired to the CardputerZero's Grove port (G14 TX, G15 RX).
 *          Which of the two pins is RX is found by listening: until a valid packet arrives the CYD only listens,
 *          on IO27 then IO22 in turn, and drives the other pin only once it has heard the host on this one.
 *   Wi-Fi  (0.8) TCP port CYD_TCP_PORT once WIFI_SET gave it a network: token first, then the same packets. HELLO's
 *          baud means nothing there. A HELLO on a wire takes the keys back (the wire wins).
 * (0.9) SCAN runs a Wi-Fi scan in the background and sends the networks unasked (SCAN_RESULT); TOUCH_MODE makes touches
 * on the picture area go to the host as raw TOUCH x,y instead of keys (the key bar still sends keys).
 * (0.10) MONITOR: the radio listens in promiscuous mode (never transmits) and the frames go out as FRAME packets.
 * (0.12) MONITOR with STORE: off the network, the frames kept in a RAM ring and read back later (MON_FETCH).
 * (0.12.1) DIAG: the reset reason, a boot count, the longest main-loop pass and what it was doing, Wi-Fi drops.
 * (0.12.2) DIAG also: heap, and where the last crash was (the core dump's summary).
 * (0.12.3) Each UART driver is installed once, at boot: a Grove link that ends only lets go of its TX pin.
 * (0.13) Two memory profiles, chosen at boot from the saved network (see "memory profiles" in setup()).
 * (0.14) VIEW's scaled drawing sends each source row once for all the screen rows it covers (the host's half-size
 *        video: VIEW zoom with half the area's height draws every pixel 2x2), and an exact 2x zoom needs no division.
 * Every link starts at 115200 baud; the host's HELLO names a faster rate and both switch after the reply. With no
 * valid packet for IDLE_MS a link drops back to 115200 (and the waiting screen shows if no link is left), so a
 * host that restarts or a cable that is replugged always finds it again.
 */
#include <Arduino.h>
#include <ESPmDNS.h>
#include <Preferences.h>
#include <SPI.h>
#include <TFT_eSPI.h>
#include <Update.h>
#include <WiFi.h>
#include <XPT2046_Touchscreen.h>
#include <driver/rtc_io.h>
#include <driver/uart.h>
#include <esp_heap_caps.h>
#include <esp32/rom/miniz.h>
#include <esp_sleep.h>
#include <esp_core_dump.h>
#include <esp_wifi.h>
#include <lwip/sockets.h>
#include <tjpgd.h> /* TJpg_Decoder's TJpgDec R0.03, used directly: one session per core */

#include "cydproto.h"

#define FW_VERSION "0.15.10"

#ifndef CYD_PANEL
#define CYD_PANEL 0 /* 0 ILI9341, 1 ST7789 */
#endif
#if CYD_PANEL == 1
#define CYD_PANEL_NAME "ST7789"
#else
#define CYD_PANEL_NAME "ILI9341"
#endif
#ifndef CYD_ROTATION
#define CYD_ROTATION 1
#endif
/* raw XPT2046 readings at the screen edges; swap MIN and MAX of an axis if touches land mirrored */
#ifndef TOUCH_X_MIN
#define TOUCH_X_MIN 200
#endif
#ifndef TOUCH_X_MAX
#define TOUCH_X_MAX 3700
#endif
#ifndef TOUCH_Y_MIN
#define TOUCH_Y_MIN 240
#endif
#ifndef TOUCH_Y_MAX
#define TOUCH_Y_MAX 3800
#endif

#define BASE_BAUD 115200
#define IDLE_MS 3000
#define PARTIAL_MS 200
#define PROBE_MS 1200
#define KEEP_PIN_MS 10000 /* after a link: stay on the RX pin that worked before searching again */
#define RX_FIFO_IRQ 16    /* empty the 128-byte FIFO at 16, not 120: at 2.5 Mbaud the default leaves 32 us */
#define SCREEN_W 320
#define SCREEN_H 240
#define BAR_H 48
#define BAR_Y (SCREEN_H - BAR_H)
#define STATUS_Y (barY - 20)
#define NKEYS 6
#define KEY_W 53

#define BL_PIN 21
#define BL_CH 0
#define T_CLK 25
#define T_MISO 39
#define T_MOSI 32
#define T_CS 33
#define T_IRQ 36
#define GROVE_A 27 /* CN1: tried as RX first (the CardputerZero's TX, yellow) */
#define GROVE_B 22 /* CN1 (also on P3) */

struct Link {
    HardwareSerial *ser; /* nullptr: the Wi-Fi link (tcpClient) */
    const char *name;
    bool probe; /* Grove: RX pin found by listening, TX driven only once linked */
    uint8_t *rx;
    cyd_parser parser;
    uint32_t baud, lastValid, lastByte, lastSwap, keepPinUntil;
    bool linked;
    int8_t rxPin, txPin;
    volatile uint16_t errFrame, errFifo, errBuffer, errOther; /* UART receive errors, sent in every PONG */
    uint16_t pktOk, pktBadCrc, pktPartial;                   /* packets: whole, damaged, given up half-way */
    uint32_t busyUs;                                         /* time spent decoding and drawing */
};

static TFT_eSPI tft;
static SPIClass touchSpi(VSPI);
static XPT2046_Touchscreen ts(T_CS, T_IRQ);

/* Static data has a fixed segment (dram0_0_seg) and the Wi-Fi libraries fill most of what was left: the Grove buffer
 * comes from the heap (setup), and the Wi-Fi link shares the USB one (the host uses one link at a time; a wired
 * HELLO only comes after it has closed the TCP connection) */
static uint8_t rxUsb[CYD_MAX_PAYLOAD];
static uint16_t pix[CYD_MAX_RECT_PIX];
static tinfl_decompressor inflater; /* ~11 KB: static, the loop task's stack is 8 KB */
static volatile uint32_t pushUs;     /* time spent handing pixels to the display (or waiting for it) */
static void workerWait();

static uint8_t tx[CYD_MAX_SEND + CYD_OVERHEAD];

static Link usb = {&Serial, "USB", false, rxUsb};
static Link grove = {&Serial2, "Grove", true, nullptr};
static Link tcp = {nullptr, "Wi-Fi", false, rxUsb};
static Link *const links[] = {&usb, &grove};
static Link *active; /* the link that said HELLO last: keys go there */
static WiFiClient tcpClient;
static bool tcpOpen, tcpAuthed; /* a client is there; it sent the right token */

static uint8_t txSeq, blLevel = 255;
static uint16_t srcH = 0;     /* VIEW: pictures srcH rows tall are stretched to the whole area (0: drawn 1:1) */
static bool zoom;             /* VIEW mode 1: scaled the same both ways (aspect kept), the sides cropped */
static int32_t zoomOff;       /* zoom: screen columns cropped on the left */
static uint16_t barY = BAR_Y; /* the picture area ends here: SCREEN_H when the host asked for no key bar (the keys
                                 still work where they were, unseen) */
#define TOUCHING (NKEYS + 1) /* pressed: a touch on the picture area, sent as TOUCH (touch mode) */
static int pressed = -1; /* key index, NKEYS for a swallowed wake touch, TOUCHING, -1 none */
static uint32_t lastTouch, lastPoll, touchSentAt;
static bool touchMode;           /* TOUCH_MODE: the picture area sends raw touches */
static uint16_t touchX, touchY;  /* the last TOUCH sent */

static const uint8_t keyIds[NKEYS] = {CYD_K_ESC, CYD_K_LEFT, CYD_K_UP, CYD_K_DOWN, CYD_K_RIGHT, CYD_K_ENTER};

/* ---- diagnostics (0.12.1, DIAG): the longest main-loop pass and what it was doing, the reset reason, Wi-Fi drops ----
 * A Sect times the part of loop() it is declared in; a nested Sect's time counts for itself, not its caller, so a
 * pass's tag is the part that took the longest by itself. Main loop only (not the JPEG worker, not event handlers). */
static uint8_t passTag, maxTag, recentTag;
static uint32_t passTagUs, sectChild, maxMs, recentMs, bootCount;
static uint32_t passEnd, gapMs, recentGapMs; /* passEnd: micros() at the end of the last pass's body, 0: none yet */
/* the lowest free heap, kept where a panic reset leaves it: the next boot reports the crashed boot's */
#define HEAP_MAGIC 0xC7D0BEEF
RTC_NOINIT_ATTR static uint32_t rtcHeapMagic, rtcMinHeap;
static uint32_t prevMinHeap;
static uint32_t bootLargest;   /* the largest free heap block before Wi-Fi started */
static bool wifiProfile;       /* the WIFI memory profile (0.13): a network saved with the radio on */
static bool restartPending;    /* a WIFI_SET changed the profile: restart after its ACK */
static uint8_t crashState; /* 0 none, 1 crash holds the last core dump's summary, 2 a dump that couldn't be read */
static esp_core_dump_summary_t crash;

static void crashRead() { /* at boot: the last panic's core dump, kept here for DIAG, then erased */
    size_t addr, size;
    if (esp_core_dump_image_get(&addr, &size) != ESP_OK)
        return; /* none (or no coredump partition) */
    crashState = esp_core_dump_get_summary(&crash) == ESP_OK ? 1 : 2;
    esp_core_dump_image_erase();
}
static volatile uint32_t wifiDrops;      /* written by the Wi-Fi event task */
static volatile uint8_t wifiDropReason;

static uint32_t tagUs[16]; /* 0.15.6: each tag's own time (not its nested parts') since the last DIAG */
static uint32_t tagSince;  /* millis() of the last DIAG */

struct Sect {
    uint8_t tag;
    uint32_t t0, outer;
    explicit Sect(uint8_t g) : tag(g), t0(micros()), outer(sectChild) { sectChild = 0; }
    ~Sect() {
        uint32_t d = micros() - t0, self = d - sectChild;
        tagUs[tag & 15] += self;
        if (self > passTagUs) {
            passTagUs = self;
            passTag = tag;
        }
        sectChild = outer + d;
    }
};

static void diagGap(uint32_t t0) { /* at the start of a pass: since the last one ended */
    if (passEnd) {
        uint32_t ms = (t0 - passEnd) / 1000;
        gapMs = ms > gapMs ? ms : gapMs;
        recentGapMs = ms > recentGapMs ? ms : recentGapMs;
    }
}

static void diagPass(uint32_t us) {
    if (us - sectChild > passTagUs) /* the untimed rest took longer than any part */
        passTag = CYD_DT_OTHER;
    uint32_t ms = us / 1000;
    passEnd = micros();
    passEnd += !passEnd;
    if (ms > maxMs) {
        maxMs = ms;
        maxTag = passTag;
    }
    if (ms > recentMs) {
        recentMs = ms;
        recentTag = passTag;
    }
}

static void put32(uint8_t *a, uint32_t v) {
    for (int b = 0; b < 4; b++)
        a[b] = v >> (8 * b);
}

/* WiFiClient::write waits up to 10 x 1 s for a socket that can't take more (a peer gone half-open): the loop, and with
 * it USB and Grove, would stall that long. This gives up after TCP_SEND_MS and pollTcp drops the client instead. */
#define TCP_SEND_MS 300
static bool tcpBroken;

static void tcpWrite(const uint8_t *b, size_t n) {
    int fd = tcpClient.fd();
    uint32_t t0 = millis();
    while (n && fd >= 0 && !tcpBroken) {
        int r = lwip_send(fd, b, n, MSG_DONTWAIT);
        if (r > 0) {
            b += r;
            n -= r;
        } else if ((r < 0 && errno != EAGAIN && errno != EWOULDBLOCK) || millis() - t0 >= TCP_SEND_MS)
            tcpBroken = true;
        else
            delay(1);
    }
}

/* 0.15.9: received raw as well, one lwip_recv for up to n bytes. Through WiFiClient each 1436-byte fill cost an ioctl, a
 * recv and two copies (~10 ms of a Wi-Fi frame). Nothing is read through WiFiClient, so no bytes wait in its buffer.
 * 0: nothing there yet (or the connection went: tcpBroken). */
static int tcpRead(uint8_t *b, size_t n) {
    int fd = tcpClient.fd();
    int r = fd >= 0 ? lwip_recv(fd, b, n, MSG_DONTWAIT) : -1;
    if (r > 0)
        return r;
    if (!(r < 0 && fd >= 0 && (errno == EAGAIN || errno == EWOULDBLOCK)))
        tcpBroken = true; /* 0: the host closed it */
    return 0;
}

static void send(Link &l, uint8_t type, uint8_t seq, const uint8_t *payload, uint16_t len) {
    size_t n = cyd_pack(tx, type, seq, payload, len);
    if (!l.ser) {
        Sect s(CYD_DT_TCP_WRITE);
        tcpWrite(tx, n);
        return;
    }
    Sect s(CYD_DT_UART);
    if (!l.probe) {
        l.ser->write(tx, n);
        return;
    }
    /* The CardputerZero's Grove UART (the Pi's mini UART) has an 8-byte receive FIFO: send in bursts it can take */
    for (size_t i = 0; i < n; i += 6) {
        l.ser->write(tx + i, n - i < 6 ? n - i : 6);
        l.ser->flush();
        delayMicroseconds(60);
    }
}

static void reply(Link &l, uint8_t type, uint8_t seq) { send(l, type, seq, nullptr, 0); }

static void nak(Link &l, uint8_t seq, uint8_t reason) { send(l, CYD_NAK, seq, &reason, 1); }

static bool anyLinked() { return usb.linked || grove.linked || tcp.linked; }

/* waits until the reply is on the wire (a UART: before a baud change, sleep, restart). Not on TCP: WiFiClient::flush()
 * throws away what was received */
static void drainOut(Link &l) {
    if (l.ser)
        l.ser->flush();
}

/* ---- power: the CYD often runs from the CardputerZero's 5 V, whose budget is small (and on battery a sustained dip
 * shuts it down) ----
 * The backlight, the biggest load, fades to its level instead of jumping (and starts dim); the CPU runs at 80 MHz
 * while there is nothing to do (the UART and display clocks come from the 80 MHz APB and don't change). */
#define BOOT_BL 96 /* ~38% until the host says otherwise */
#define IDLE_SLOW_MS 2000
static uint8_t blNow;
static uint32_t blStepAt, lastWork;
static bool slowCpu;

static void fadeBacklight() {
    uint32_t now = millis();
    if (blNow == blLevel || now - blStepAt < 4)
        return;
    blStepAt = now;
    blNow = blNow < blLevel ? (blLevel - blNow > 4 ? blNow + 4 : blLevel) : (blNow - blLevel > 4 ? blNow - 4 : blLevel);
    ledcWrite(BL_CH, blNow);
}

static void cpuBusy() {
    lastWork = millis();
    if (slowCpu) {
        setCpuFrequencyMhz(240);
        slowCpu = false;
    }
}

static void setBacklight(uint8_t level) { /* the target: fadeBacklight() gets there */
    blLevel = level;
}

static void drawKey(int i, bool down) {
    Sect s(CYD_DT_DRAW);
    workerWait();
    int x = 1 + i * KEY_W, y = BAR_Y + 3, w = KEY_W - 2, h = BAR_H - 5;
    uint16_t bg = down ? TFT_YELLOW : 0x2124, fg = down ? TFT_BLACK : TFT_WHITE;
    tft.fillRoundRect(x, y, w, h, 6, bg);
    tft.drawRoundRect(x, y, w, h, 6, TFT_DARKGREY);
    int cx = x + w / 2, cy = y + h / 2;
    switch (keyIds[i]) {
    case CYD_K_LEFT: tft.fillTriangle(cx - 9, cy, cx + 7, cy - 9, cx + 7, cy + 9, fg); break;
    case CYD_K_RIGHT: tft.fillTriangle(cx + 9, cy, cx - 7, cy - 9, cx - 7, cy + 9, fg); break;
    case CYD_K_UP: tft.fillTriangle(cx, cy - 9, cx - 9, cy + 7, cx + 9, cy + 7, fg); break;
    case CYD_K_DOWN: tft.fillTriangle(cx, cy + 9, cx - 9, cy - 7, cx + 9, cy - 7, fg); break;
    default:
        tft.setTextColor(fg, bg);
        tft.setTextDatum(MC_DATUM);
        tft.drawString(keyIds[i] == CYD_K_ESC ? "Esc" : "OK", cx, cy, 2);
    }
}

static void drawStatus(const char *text) {
    Sect s(CYD_DT_DRAW);
    workerWait();
    tft.fillRect(0, STATUS_Y, SCREEN_W, barY - STATUS_Y, TFT_BLACK);
    tft.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
    tft.setTextDatum(ML_DATUM);
    tft.drawString(text, 4, STATUS_Y + 10, 2);
}

static void drawWaiting() {
    Sect s(CYD_DT_DRAW);
    workerWait();
    tft.fillRect(0, 0, SCREEN_W, BAR_Y, TFT_BLACK);
    tft.setTextDatum(MC_DATUM);
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawString("CardputerZero screen", SCREEN_W / 2, 50, 4);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    tft.drawString("Waiting for the CardputerZero...", SCREEN_W / 2, 90, 2);
    tft.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
    tft.drawString("on USB, or Grove on CN1 (IO22/IO27)", SCREEN_W / 2, 112, 2);
    tft.drawString("then run cydscreen on it.", SCREEN_W / 2, 130, 2);
    drawStatus("fw " FW_VERSION "  " CYD_PANEL_NAME "  touch the keys to test");
}

static bool goodBaud(uint32_t b) { return b >= 9600 && b <= 5000000; } /* the ESP32 UART's fractional divider */

static void setBaud(Link &l, uint32_t b) {
    if (l.ser && b != l.baud) {
        l.ser->updateBaudRate(b);
        l.baud = b;
    }
}

/* Starts a UART with its interrupt on core 0. The driver's interrupt runs on the core that installs it; loop() (JPEG
 * decoding, the display's DMA) runs on core 1 and kept it waiting long enough for the 128-byte FIFO to overflow at
 * 2 Mbaud and more.
 * At boot only (0.12.3): a driver install needs its ring buffer from the heap, and when that fails Arduino-ESP32 2.0.17's
 * uartBegin dereferences NULL (esp32-hal-uart.c:464: a panic in task uart_begin, seen with Wi-Fi up: ~48 KB free,
 * fragmented). So no UART is ever ended and begun again, and a begin without room is refused instead (DIAG counts it). */
static uint8_t uartRefused;
struct BeginArgs {
    HardwareSerial *ser;
    uint32_t baud;
    int8_t rx, tx;
    SemaphoreHandle_t done;
};

static void beginTask(void *p) {
    BeginArgs *a = (BeginArgs *)p;
    a->ser->begin(a->baud, SERIAL_8N1, a->rx, a->tx, false, 20000UL, RX_FIFO_IRQ);
    xSemaphoreGive(a->done);
    vTaskDelete(nullptr);
}

static void beginOnCore0(HardwareSerial *ser, uint32_t baud, int8_t rx, int8_t tx, size_t rxBuf) {
    if (heap_caps_get_largest_free_block(MALLOC_CAP_8BIT) < rxBuf + 4096) { /* the ring, the queue, the event task */
        uartRefused++;
        return;
    }
    BeginArgs a = {ser, baud, rx, tx, xSemaphoreCreateBinary()};
    xTaskCreatePinnedToCore(beginTask, "uart_begin", 4096, &a, 5, nullptr, 0);
    xSemaphoreTake(a.done, portMAX_DELAY);
    vSemaphoreDelete(a.done);
}

static void countError(Link &l, hardwareSerial_error_t e) {
    switch (e) {
    case UART_FRAME_ERROR: l.errFrame++; break;
    case UART_FIFO_OVF_ERROR: l.errFifo++; break;
    case UART_BUFFER_FULL_ERROR: l.errBuffer++; break;
    default: l.errOther++;
    }
}

static void watchErrors(Link &l) {
    l.ser->onReceiveError([&l](hardwareSerial_error_t e) { countError(l, e); });
}

/* Grove: the first valid packet on rxPin shows the wiring, so the other pin becomes TX */
static void groveFound(Link &l) {
    if (!l.probe || l.txPin >= 0)
        return;
    l.txPin = l.rxPin == GROVE_A ? GROVE_B : GROVE_A;
    /* straight to the IDF, not setPins: the core's TX bookkeeping would skip a pin it thinks is attached already, and
     * groveRelease detaches it behind the core's back */
    uart_set_pin(UART_NUM_2, l.txPin, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE, UART_PIN_NO_CHANGE);
}

static void groveRelease(Link &l) {
    if (!l.probe || l.txPin < 0)
        return;
    /* stop driving it, since the wiring may be the other way round next time: the pin leaves the UART's TX signal and
     * becomes an input again. The driver, its buffers and RX stay as they are (no end()/begin(): see beginOnCore0) */
    pinMatrixOutDetach(l.txPin, false, false);
    pinMode(l.txPin, INPUT_PULLUP);
    l.txPin = -1;
    l.keepPinUntil = millis() + KEEP_PIN_MS;
}

/* One decoded JPEG block: copied to a DMA buffer and sent while the decoder works on the next one */
/* ---- JPEG on both cores ----
 * Two TJpgDec sessions (all their state is in JDEC and its workspace): a worker task on core 0 and the main loop on
 * core 1. A JPEG goes to the worker when it is free (copied: the receive buffer is reused), else it is decoded here,
 * at the same time. Blocks reach the display under tftLock. Order is kept: a picture overlapping the worker's waits
 * for it, and everything else that draws waits until the worker is done (workerWait). */
struct Jctx {
    JDEC jd;
    uint8_t work[3600] __attribute__((aligned(4)));
    const uint8_t *data;
    size_t len, pos;
    int16_t x, y;
    uint16_t w, h;
    uint16_t *strip; /* one row of blocks (up to 320x16), sent to the display in one go: per-block sends cost more */
};
static Jctx jMain, jWork;
#define JOB_BUF 16384
static uint8_t *jobBuf; /* from the heap: static data has a fixed ~160 KB segment, and it's full */
static SemaphoreHandle_t tftLock, jobReady, jobDone;
static volatile bool workerBusy;
static volatile uint32_t workUs; /* time the worker spent decoding */

static size_t jIn(JDEC *jd, uint8_t *buf, size_t n) {
    Jctx *c = (Jctx *)jd->device;
    if (n > c->len - c->pos)
        n = c->len - c->pos;
    if (buf)
        memcpy(buf, c->data + c->pos, n);
    c->pos += n;
    return n;
}

/* where source row y lands: 1:1, or stretched so srcH rows fill the picture area (VIEW) */
static int16_t mapY(int32_t y) { return srcH ? (int16_t)(y * barY / srcH) : (int16_t)y; }

/* draws source rows, stretched when a VIEW asked for it (each row repeated over the screen rows it covers) */
/* zoom: the screen columns [*a, *b) that source columns [x, x + w) cover */
static void zoomCols(int32_t x, int32_t w, int16_t *a, int16_t *b) {
    int32_t l = x * barY / srcH - zoomOff, r = (x + w) * barY / srcH - zoomOff;
    *a = l < 0 ? 0 : l;
    *b = r > SCREEN_W ? SCREEN_W : r;
}

static uint16_t zline[SCREEN_W]; /* zoom: one scaled row (used under tftLock, or with the worker idle) */

/* one row of w pixels on screen rows [d, e) (clipped to the picture area and the right edge): one address window,
 * the row pushed once per screen row (0.14; before, a pushImage for each screen row) */
static void pushRows(int16_t x, int16_t d, int16_t e, uint16_t w, const uint16_t *row) {
    if (e > barY)
        e = barY;
    if (x + w > SCREEN_W)
        w = x < SCREEN_W ? SCREEN_W - x : 0;
    if (d >= e || !w)
        return;
    tft.startWrite();
    tft.setAddrWindow(x, d, w, e - d);
    for (int16_t n = d; n < e; n++)
        tft.pushPixels(row, w); /* swaps the bytes as pushImage does (setSwapBytes) */
    tft.endWrite();
}

static void drawPix(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *px) {
    if (!srcH) {
        tft.pushImage(x, y, w, h, px);
        return;
    }
    if (zoom) {
        int16_t a, b;
        zoomCols(x, w, &a, &b);
        if (b <= a)
            return;
        bool twice = barY == 2 * srcH; /* the host's half-size video: each source column twice */
        for (uint16_t j = 0; j < h; j++) {
            int16_t d = mapY(y + j), e = mapY(y + j + 1);
            if (d >= e || d >= barY)
                continue;
            const uint16_t *row = px + (uint32_t)j * w;
            for (int16_t c = a; c < b; c++) {
                int32_t sx = (twice ? (c + zoomOff) >> 1 : (c + zoomOff) * srcH / barY) - x;
                zline[c - a] = row[sx < 0 ? 0 : sx >= w ? w - 1 : sx];
            }
            pushRows(a, d, e, b - a, zline);
        }
        return;
    }
    for (uint16_t j = 0; j < h; j++)
        pushRows(x, mapY(y + j), mapY(y + j + 1), w, px + (uint32_t)j * w);
}

static void drawFill(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t c) {
    int16_t a = mapY(y), b = mapY(y + h);
    if (srcH && b > barY)
        b = barY;
    if (b <= a)
        return;
    if (zoom) {
        int16_t l, r;
        zoomCols(x, w, &l, &r);
        if (r > l)
            tft.fillRect(l, a, r - l, b - a, c);
        return;
    }
    tft.fillRect(x, a, w, b - a, c);
}

static void jPush(int16_t x, int16_t y, uint16_t w, uint16_t h, uint16_t *pix) {
    uint16_t lim = srcH ? srcH : barY;
    if (y >= lim || x >= SCREEN_W)
        return; /* below the picture area (the touch keys) */
    if (y + h > lim)
        h = lim - y;
    uint32_t t = micros();
    xSemaphoreTake(tftLock, portMAX_DELAY);
    drawPix(x, y, w, h, pix); /* clips at the screen's right edge itself */
    xSemaphoreGive(tftLock);
    pushUs += micros() - t;
}

static int jOut(JDEC *jd, void *bitmap, JRECT *r) {
    Jctx *c = (Jctx *)jd->device;
    uint16_t bw = r->right - r->left + 1, bh = r->bottom - r->top + 1;
    if (!c->strip || c->w > SCREEN_W || bh > 16) { /* no strip buffer: block by block */
        jPush(c->x + r->left, c->y + r->top, bw, bh, (uint16_t *)bitmap);
        return 1;
    }
    const uint16_t *src = (const uint16_t *)bitmap;
    for (uint16_t j = 0; j < bh; j++)
        memcpy(c->strip + j * c->w + r->left, src + j * bw, bw * 2);
    if (r->right + 1 >= c->w) /* the row of blocks is complete */
        jPush(c->x, c->y + r->top, c->w, bh, c->strip);
    return 1;
}

static JRESULT jPrepare(Jctx *c, const uint8_t *data, size_t len, int16_t x, int16_t y) {
    c->data = data;
    c->len = len;
    c->pos = 0;
    c->x = x;
    c->y = y;
    JRESULT r = jd_prepare(&c->jd, jIn, c->work, sizeof c->work, c);
    c->w = c->jd.width;
    c->h = c->jd.height;
    return r;
}

static void workerTask(void *) {
    for (;;) {
        xSemaphoreTake(jobReady, portMAX_DELAY);
        uint32_t t = micros();
        jd_decomp(&jWork.jd, jOut, 0); /* prepared by the main loop */
        workUs += micros() - t;
        workerBusy = false;
        xSemaphoreGive(jobDone);
    }
}

static void workerStart() {
    xSemaphoreTake(jobDone, 0); /* a leftover "done" from the last job */
    workerBusy = true;
    xSemaphoreGive(jobReady);
}

static void workerWait() {
    if (!workerBusy)
        return;
    Sect s(CYD_DT_WAIT);
    while (workerBusy)
        xSemaphoreTake(jobDone, portMAX_DELAY);
}

static bool overlaps(const Jctx &a, const Jctx &b) {
    return a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
}

static void monitorStop(bool restore = true);
static Link *monLink; /* the monitor runs; its frames go there */
static volatile uint8_t stState; /* a stored monitor (0.12): CYD_MON_NONE, RUNNING, DONE */

static void unlink(Link &l) {
    l.linked = false;
    if (monLink == &l)
        monitorStop();
    if (active == &l)
        active = usb.linked ? &usb : grove.linked ? &grove : tcp.linked ? &tcp : nullptr;
    if (!anyLinked()) {
        setBacklight(BOOT_BL);
        drawWaiting();
    }
}

/* ---- Wi-Fi link (0.8) ----
 * The network and token come over a wire (WIFI_SET) and stay in NVS. A station with auto-reconnect, mDNS
 * _cydscreen._tcp, and a TCP server taking one client at a time: it must send the token within TOKEN_MS, and a
 * client that goes quiet for IDLE_MS is dropped (the host PINGs every second), so a vanished host never blocks the
 * next one. */
#define TOKEN_MS 2000
static WiFiServer tcpServer(CYD_TCP_PORT);
static Preferences prefs;
static bool wifiOn, mdnsUp, wifiKeepOff; /* wifiKeepOff: a network is saved but the radio stays off */
static char wifiSsid[33], wifiPass[65], hostName[16];
static uint8_t wifiToken[CYD_TOKEN_LEN], tokGot[CYD_TOKEN_LEN], tokN;
static uint32_t tcpAt, acceptAt;
/* the station (0.14.1): seen on the device to sit "connecting" for minutes with no attempt on the air and no event at
 * all. Every begin is now recorded (DIAG), and a begin followed by CYD_JOIN_QUIET_MS without a station event restarts
 * the station (joinWatch). */
static int32_t connectErr = -1;          /* esp_wifi_connect's result at the last begin; -1: its config failed */
static uint32_t beginAt;                 /* uptime ms of the last begin, 0: none */
static volatile uint32_t staEventAt;     /* uptime ms of the last station event, 0: none (the Wi-Fi event task) */
static volatile uint8_t staEvent;
static uint16_t staRestarts;
#define MDNS_RETRY_MS 5000 /* MDNS.begin can take a while and fail: not on every pass */
static uint32_t mdnsAt;    /* the last MDNS.begin on this network, 0: none yet */

static void tcpDrop() {
    tcpClient.stop();
    tcpOpen = tcpAuthed = tcpBroken = false;
    if (tcp.linked)
        unlink(tcp);
}

static void wifiOff() {
    if (!wifiOn)
        return;
    Sect s(CYD_DT_WIFI);
    wifiOn = false; /* first: the disconnect event below isn't counted as a drop */
    tcpDrop();
    tcpServer.end();
    if (mdnsUp || mdnsAt) /* also a begin that failed half-way */
        MDNS.end();
    mdnsUp = false;
    mdnsAt = 0;
    WiFi.disconnect(true);
    WiFi.mode(WIFI_OFF);
}

static void wifiStart() {
    wifiOff();
    Sect s(CYD_DT_WIFI);
    cyd_parser_init(&tcp.parser, tcp.rx, CYD_MAX_PAYLOAD);
    tcp.baud = BASE_BAUD;
    uint8_t mac[6];
    WiFi.macAddress(mac);
    snprintf(hostName, sizeof hostName, "cyd-%02x%02x%02x", mac[3], mac[4], mac[5]);
    WiFi.setHostname(hostName);
    WiFi.mode(WIFI_STA);
    WiFi.setSleep(false); /* modem sleep adds up to a DTIM period (~100 ms) to every reply */
    WiFi.setAutoReconnect(true);
    /* the config, then the connect ourselves, always: begin(connect) hides esp_wifi_connect's error, a failed
     * set_config returns before it (the station then idles with no event), and begin's own return is Arduino's
     * event-driven status, which can still say CONNECT_FAILED from before the restart */
    WiFi.begin(wifiSsid, wifiPass[0] ? wifiPass : nullptr, 0, nullptr, false);
    connectErr = wifiSsid[0] ? esp_wifi_connect() : ESP_FAIL;
    beginAt = millis() | 1;
    tcpServer.begin();
    tcpServer.setNoDelay(true);
    wifiOn = true;
}

static bool profileBoot() { /* the memory profile: what wifiBoot will do with the saved network */
    Preferences p;
    char s[33] = "";
    bool wifi = p.begin("cydwifi", true) && p.getString("ssid", s, sizeof s) && s[0] &&
                p.getBytesLength("token") == CYD_TOKEN_LEN && !p.getUChar("off", 0);
    p.end();
    return wifi;
}

/* WIFI_SET: 0 done (ACK), else a NAK reason. Saved first; Wi-Fi restarts only if something changed. */
static int wifiSet(const uint8_t *p, uint16_t len) {
    if (len < 1)
        return CYD_E_LENGTH;
    monitorStop(); /* a new network: the monitor ends, as it would at a HELLO (a stored one keeps its ring) */
    if (p[0] == 0) { /* forget */
        prefs.clear();
        wifiSsid[0] = 0;
        wifiKeepOff = false;
        restartPending = profileBoot() != wifiProfile; /* what was saved: a failed write doesn't restart (and loop) */
        if (!restartPending) /* restarting: the radio stays as it is until then, so an ACK over TCP still leaves */
            wifiOff();
        return 0;
    }
    uint8_t sl = p[0];
    if (sl > 32 || len < 2u + sl)
        return CYD_E_RANGE;
    uint8_t pl = p[1 + sl];
    if (pl > 64 || (len != 2u + sl + pl + CYD_TOKEN_LEN && len != 3u + sl + pl + CYD_TOKEN_LEN))
        return CYD_E_LENGTH;
    char ssid[33], pass[65];
    memcpy(ssid, p + 1, sl);
    ssid[sl] = 0;
    memcpy(pass, p + 2 + sl, pl);
    pass[pl] = 0;
    const uint8_t *tok = p + 2 + sl + pl;
    bool off = len > 2u + sl + pl + CYD_TOKEN_LEN && (tok[CYD_TOKEN_LEN] & CYD_WIFI_KEEP_OFF);
    if (wifiOn == !off && wifiKeepOff == off && !strcmp(ssid, wifiSsid) && !strcmp(pass, wifiPass) &&
        !memcmp(tok, wifiToken, CYD_TOKEN_LEN))
        return 0;
    strcpy(wifiSsid, ssid);
    strcpy(wifiPass, pass);
    memcpy(wifiToken, tok, CYD_TOKEN_LEN);
    {
        Sect s(CYD_DT_FLASH);
        prefs.putString("ssid", wifiSsid);
        prefs.putString("pass", wifiPass);
        prefs.putBytes("token", wifiToken, CYD_TOKEN_LEN);
        prefs.putUChar("off", off);
    }
    wifiKeepOff = off;
    /* radio on in the cable profile, or off in the Wi-Fi one: restart into the other (judged by what was saved, so a
     * failed write doesn't restart into the same profile again and again). The radio stays as it is until then. */
    restartPending = profileBoot() != wifiProfile;
    if (restartPending)
        return 0;
    if (off)
        wifiOff(); /* saved, not joined: nothing in the air to disturb the wire */
    else
        wifiStart();
    return 0;
}

static void wifiInfo(Link &l, uint8_t seq) {
    uint8_t a[2 + 4 + 2 + 32 + 1 + sizeof hostName];
    Sect s(CYD_DT_WIFI);
    bool up = wifiOn && WiFi.status() == WL_CONNECTED;
    IPAddress ip = up ? WiFi.localIP() : IPAddress(0, 0, 0, 0);
    size_t sl = strlen(wifiSsid), /* the saved network, joined or not */ hl = wifiOn ? strlen(hostName) : 0, n = 0;
    a[n++] = !wifiOn ? CYD_WIFI_OFF : up ? CYD_WIFI_CONNECTED : CYD_WIFI_CONNECTING;
    for (int i = 0; i < 4; i++)
        a[n++] = ip[i];
    a[n++] = (uint8_t)(int8_t)(up ? WiFi.RSSI() : 0);
    a[n++] = sl;
    memcpy(a + n, wifiSsid, sl);
    n += sl;
    a[n++] = hl;
    memcpy(a + n, hostName, hl);
    n += hl;
    send(l, CYD_WIFI_INFO, seq, a, n);
}

static bool tokenOk() { /* constant time: a wrong guess learns nothing from how long it took */
    uint8_t d = 0;
    for (int i = 0; i < CYD_TOKEN_LEN; i++)
        d |= tokGot[i] ^ wifiToken[i];
    return d == 0;
}

static void pollLink(Link &l);

static Link *scanLink;

/* a begin that brought no station event within CYD_JOIN_QUIET_MS while not connected: start the station again (once
 * per quiet period; an absent AP still gives an event every few seconds, so this only catches a stuck station) */
static void joinWatch(uint32_t now) {
    /* not while a WIFI_SET's restart is pending (the radio stays as it is for the ACK), nor with no network to join or
     * one kept off; an association waiting for DHCP (last event: connected) is progress, not stuck */
    if (!beginAt || scanLink || restartPending || wifiKeepOff || !wifiSsid[0] || now - beginAt < CYD_JOIN_QUIET_MS ||
        (staEventAt && now - staEventAt < CYD_JOIN_QUIET_MS) || staEvent == ARDUINO_EVENT_WIFI_STA_CONNECTED)
        return;
    bool up;
    {
        Sect s(CYD_DT_WIFI);
        up = WiFi.status() == WL_CONNECTED;
    }
    if (up)
        return;
    staRestarts++;
    wifiStart();
}

static void pollTcp() {
    if (!wifiOn)
        return;
    uint32_t now = millis();
    joinWatch(now);
    if (!wifiOn)
        return;
    if (!mdnsUp && (!mdnsAt || now - mdnsAt >= MDNS_RETRY_MS)) {
        bool up;
        {
            Sect s(CYD_DT_WIFI);
            up = WiFi.status() == WL_CONNECTED;
        }
        if (up) {
            Sect s(CYD_DT_MDNS);
            mdnsAt = now ? now : 1;
            if (MDNS.begin(hostName)) { /* mdns follows later reconnects itself */
                MDNS.addService("cydscreen", "tcp", CYD_TCP_PORT);
                mdnsUp = true;
            }
        }
    }
    if (now - acceptAt >= 50) { /* accept() costs: not on every pass */
        Sect s(CYD_DT_ACCEPT);
        acceptAt = now;
        if (tcpServer.hasClient()) {
            WiFiClient c = tcpServer.available();
            if (tcpOpen && tcpClient.connected())
                c.stop(); /* one at a time: a stale one goes within IDLE_MS */
            else {
                tcpDrop();
                tcpClient = c;
                tcpClient.setNoDelay(true);
                tcpOpen = true;
                tokN = 0;
                tcpAt = now;
            }
        }
    }
    if (!tcpOpen)
        return;
    static uint32_t checkAt;
    bool up = !tcpBroken;
    if (up && now - checkAt >= 50) { /* 0.15.7: connected() is a socket call: ~1.3 ms a frame when on every pass */
        Sect s(CYD_DT_TCP_CHECK);
        checkAt = now;
        up = tcpClient.connected();
    }
    if (!up) {
        tcpDrop();
        return;
    }
    Sect s(CYD_DT_TCP_READ);
    if (!tcpAuthed) {
        int n;
        while (tokN < CYD_TOKEN_LEN && (n = tcpRead(tokGot + tokN, CYD_TOKEN_LEN - tokN)) > 0)
            tokN += n;
        if (tokN == CYD_TOKEN_LEN && tokenOk()) {
            tcpAuthed = true;
            tcp.parser.state = 0;
            tcp.lastValid = tcp.lastByte = now;
        } else if (tokN == CYD_TOKEN_LEN || now - tcpAt > TOKEN_MS) {
            tcpDrop();
            return;
        }
    }
    if (tcpAuthed) {
        pollLink(tcp);
        if (tcpBroken || millis() - tcp.lastValid > IDLE_MS)
            tcpDrop();
    }
}

static void wifiBoot() { /* the network saved by the last WIFI_SET, if any */
    prefs.begin("cydwifi", false);
    if (prefs.getString("ssid", wifiSsid, sizeof wifiSsid) && wifiSsid[0] &&
        prefs.getBytes("token", wifiToken, CYD_TOKEN_LEN) == CYD_TOKEN_LEN) {
        if (!prefs.getString("pass", wifiPass, sizeof wifiPass))
            wifiPass[0] = 0;
        wifiKeepOff = prefs.getUChar("off", 0) != 0;
        if (!wifiKeepOff)
            wifiStart();
    } else
        wifiSsid[0] = 0;
}

/* ---- Wi-Fi scan (0.9): read-only, a normal active scan in STA mode. With the Wi-Fi link off the radio is on for the
 * scan only. The results go to the link that asked, as SCAN_RESULT packets (as many networks per packet as fit). */
/* scanLink (declared above pollTcp): a scan is running; its results go there */

static uint32_t scanAt; /* millis() the running scan started */
#define SCAN_WAIT_MS 7000 /* the service waits 8 s for the result */

static int scanStart(Link &l, uint32_t maxMs) {
    if (monLink || stState == CYD_MON_RUNNING)
        return CYD_E_RANGE; /* the radio is listening */
    if (!scanLink) {
        if (!wifiOn)
            WiFi.mode(WIFI_STA);
        if (WiFi.scanNetworks(true, false, false, maxMs) == WIFI_SCAN_FAILED) {
            if (!wifiOn)
                WiFi.mode(WIFI_OFF);
            return CYD_E_RANGE;
        }
        scanAt = millis();
    }
    scanLink = &l; /* a second SCAN while one runs: the running one answers it */
    return 0;
}

static void pollScan() {
    if (!scanLink)
        return;
    int16_t n = WiFi.scanComplete();
    if (n == WIFI_SCAN_RUNNING)
        return;
    /* Arduino gives up at 20x the channel time (4 s), a little before a scan here ends; the scan still ends, and
     * scanComplete then gives its count: wait for that, up to SCAN_WAIT_MS */
    if (n < 0 && millis() - scanAt < SCAN_WAIT_MS)
        return;
    bool failed = n < 0; /* 0.14.2: said as a packet count of 0 (before, it came as "no networks") */
    if (failed)
        n = 0;
    /* pass 0 counts the packets, pass 1 sends them */
    uint8_t a[CYD_MAX_REPLY];
    int packets = 0;
    for (int pass = 0; pass < 2; pass++) {
        int len = 3, idx = 0;
        for (int i = 0; i <= n; i++) {
            const wifi_ap_record_t *r = i < n ? (const wifi_ap_record_t *)WiFi.getScanInfoByIndex(i) : nullptr;
            size_t sl = r ? strnlen((const char *)r->ssid, 32) : 0;
            if (!r || len + 10 + sl > sizeof a) { /* the end, or this one doesn't fit: the packet goes */
                if (pass && scanLink->linked) {
                    a[0] = CYD_SCAN_WIFI;
                    a[1] = idx;
                    a[2] = failed ? 0 : packets;
                    send(*scanLink, CYD_SCAN_RESULT, txSeq++, a, len);
                }
                idx++;
                len = 3;
                if (!r)
                    break;
            }
            if (pass) {
                memcpy(a + len, r->bssid, 6);
                a[len + 6] = (uint8_t)r->rssi;
                a[len + 7] = r->primary;
                a[len + 8] = r->authmode;
                a[len + 9] = sl;
                memcpy(a + len + 10, r->ssid, sl);
            }
            len += 10 + sl;
        }
        packets = idx;
    }
    WiFi.scanDelete();
    if (!wifiOn)
        WiFi.mode(WIFI_OFF);
    scanLink = nullptr;
}

/* ---- Wi-Fi monitor (0.10): listen only ----
 * Promiscuous mode on one channel, or hopping 1..13 (a channel every dwell ms, from loop()). The radio's receive
 * callback (the Wi-Fi task) copies each frame, cut to what was asked, into a ring of slots in FRAME's wire format;
 * when the ring is full the oldest goes (counted). loop() packs as many as fit into FRAME packets for monLink. The
 * station is disconnected meanwhile (no link over Wi-Fi then); stopping brings back what was there. Nothing here
 * transmits: no esp_wifi_80211_tx, no scan, no connect. */
#define MON_REC 10 /* u32 us, u8 channel, i8 RSSI, u16 length, u16 captured */
#define MON_SLOT (MON_REC + CYD_MON_SNAP)
#define MON_SLOTS 48 /* 12.8 KB from the heap while it runs */
#define MON_STATS_MS 1000
static uint8_t *monRing;
static volatile uint16_t monHead, monTail; /* slots [tail, head) are waiting */
static volatile uint32_t monSeen, monDrops;
static uint32_t monSent, monHopAt, monStatsAt;
static uint16_t monDwell;
static uint8_t monCh;
static bool monHop, monFull, monWifiWas;
static portMUX_TYPE monMux = portMUX_INITIALIZER_UNLOCKED;

/* Stored monitor (0.12, CYD_MON_STORE): the same records in one byte ring, kept until the next MONITOR on (or a
 * reboot) and read back with MON_FETCH. Sized at start, while still on the network, so the rejoin and its TCP session
 * have the reserve: min(free heap - MON_RESERVE, largest free block). */
#define MON_RESERVE (40 * 1024)
#define MON_STORE_MIN 8192
#define MON_BLOCK_KEEP (24 * 1024) /* left of the largest free block */
static uint8_t *stRing;
static size_t stSize, stHead, stUsed; /* bytes [head - used, head) hold whole records, oldest first */
static uint32_t stFrames, stEndAt, stDrawAt, stFirstUs; /* stFirstUs: the first frame heard (kept or not), its us */

static void stWrite(size_t pos, const uint8_t *src, size_t n) {
    size_t a = stSize - pos < n ? stSize - pos : n;
    memcpy(stRing + pos, src, a);
    memcpy(stRing, src + a, n - a);
}

static void stRead(size_t pos, uint8_t *dst, size_t n) {
    size_t a = stSize - pos < n ? stSize - pos : n;
    memcpy(dst, stRing + pos, a);
    memcpy(dst + a, stRing, n - a);
}

static size_t stAt(size_t off) { return (stHead + stSize - stUsed + off) % stSize; } /* off bytes past the oldest */

static uint16_t stCapAt(size_t pos) { /* the captured length of the record at pos */
    uint8_t c[2];
    stRead((pos + 8) % stSize, c, 2);
    return cyd_u16(c);
}

static void stPut(const uint8_t *h, const uint8_t *f, uint16_t cap) { /* under monMux; full: the oldest go */
    size_t need = MON_REC + cap;
    while (stSize - stUsed < need) {
        stUsed -= MON_REC + stCapAt(stAt(0));
        stFrames--;
        monDrops++;
    }
    stWrite(stHead, h, MON_REC);
    stWrite((stHead + MON_REC) % stSize, f, cap);
    stHead = (stHead + need) % stSize;
    stUsed += need;
    stFrames++;
}

static void storeFree() {
    portENTER_CRITICAL(&monMux);
    uint8_t *ring = stRing;
    stRing = nullptr;
    stState = CYD_MON_NONE;
    stSize = stHead = stUsed = stFrames = 0;
    portEXIT_CRITICAL(&monMux);
    free(ring);
}

static void monRx(void *buf, wifi_promiscuous_pkt_type_t type) {
    const wifi_promiscuous_pkt_t *pk = (const wifi_promiscuous_pkt_t *)buf;
    const uint8_t *f = pk->payload;
    uint16_t n = pk->rx_ctrl.sig_len;
    n = n > 4 ? n - 4 : 0; /* sig_len counts the FCS */
    if (n < 10)
        return;
    uint16_t cap = n;
    if (!monFull) {
        if (type == WIFI_PKT_MGMT)
            cap = 24 + CYD_MON_MGMT_BODY;
        else if (type == WIFI_PKT_DATA) /* the MAC header: + addr4 (WDS), + QoS, + HT control */
            cap = 24 + ((f[1] & 3) == 3 ? 6 : 0) + (f[0] & 0x80 ? 2 + (f[1] & 0x80 ? 4 : 0) : 0);
        else
            cap = 32; /* control frames are short */
    }
    if (cap > n)
        cap = n;
    if (cap > CYD_MON_SNAP)
        cap = CYD_MON_SNAP;
    uint32_t ts = pk->rx_ctrl.timestamp;
    uint8_t h[MON_REC] = {(uint8_t)ts, (uint8_t)(ts >> 8), (uint8_t)(ts >> 16), (uint8_t)(ts >> 24),
                          (uint8_t)pk->rx_ctrl.channel, (uint8_t)(int8_t)pk->rx_ctrl.rssi, (uint8_t)n,
                          (uint8_t)(n >> 8), (uint8_t)cap, (uint8_t)(cap >> 8)};
    portENTER_CRITICAL(&monMux);
    if (monRing) {
        monSeen++;
        uint16_t next = (monHead + 1) % MON_SLOTS;
        if (next == monTail) { /* full: the oldest goes */
            monTail = (monTail + 1) % MON_SLOTS;
            monDrops++;
        }
        uint8_t *s = monRing + (size_t)monHead * MON_SLOT;
        memcpy(s, h, MON_REC);
        memcpy(s + MON_REC, f, cap);
        monHead = next;
    } else if (stRing && stState == CYD_MON_RUNNING) {
        if (!monSeen++)
            stFirstUs = ts; /* the host's anchor: its own start time, also after the oldest were dropped */
        stPut(h, f, cap);
    }
    portEXIT_CRITICAL(&monMux);
}

static void monSetChannel(uint8_t ch) {
    monCh = ch;
    esp_wifi_set_channel(ch, WIFI_SECOND_CHAN_NONE);
}

/* off the network and listening (the ring to fill is set first): nothing here transmits */
static void monRadioOn() {
    monWifiWas = wifiOn;
    wifiOff();
    WiFi.mode(WIFI_STA); /* started, never connected: it only listens */
    monSeen = monDrops = monSent = 0;
    wifi_promiscuous_filter_t flt = {WIFI_PROMIS_FILTER_MASK_MGMT | WIFI_PROMIS_FILTER_MASK_DATA |
                                     WIFI_PROMIS_FILTER_MASK_CTRL};
    wifi_promiscuous_filter_t ctl = {WIFI_PROMIS_CTRL_FILTER_MASK_ALL};
    esp_wifi_set_promiscuous_filter(&flt);
    esp_wifi_set_promiscuous_ctrl_filter(&ctl);
    esp_wifi_set_promiscuous_rx_cb(monRx);
    esp_wifi_set_promiscuous(true);
}

/* back to the Wi-Fi there was before (restore: the Wi-Fi link reconnects if it had a network) */
static void monRadioOff(bool restore) {
    esp_wifi_set_promiscuous(false);
    esp_wifi_set_promiscuous_rx_cb(nullptr);
    WiFi.mode(WIFI_OFF);
    if (restore && monWifiWas)
        wifiStart();
}

static void monTune(uint8_t ch, uint16_t dwell, uint8_t flags) {
    monFull = flags & CYD_MON_FULL;
    monHop = !ch;
    monDwell = dwell;
    monSetChannel(ch ? ch : 1);
    monHopAt = monStatsAt = millis();
}

/* MONITOR on: 0 done, else a NAK reason. On again while it runs: the new channel and flags. */
static int monitorStart(Link &l, uint8_t ch, uint16_t dwell, uint8_t flags) {
    if (!l.ser || ch > 13 || (!ch && dwell < 50) || scanLink || stState == CYD_MON_RUNNING)
        return CYD_E_RANGE; /* not over Wi-Fi: it would cut its own link */
    if (!monLink) {
        storeFree(); /* a new MONITOR: the stored one goes */
        uint8_t *ring = (uint8_t *)malloc((size_t)MON_SLOTS * MON_SLOT);
        if (!ring)
            return CYD_E_RANGE;
        monHead = monTail = 0;
        portENTER_CRITICAL(&monMux);
        monRing = ring;
        portEXIT_CRITICAL(&monMux);
        monRadioOn();
    }
    monLink = &l;
    monTune(ch, dwell, flags);
    drawStatus(monHop ? "Wi-Fi monitor: listening, channels 1-13" : "Wi-Fi monitor: listening");
    return 0;
}

/* MONITOR with CYD_MON_STORE, before its ACK: checks, and takes the ring while the network is still up. 0 or a NAK
 * reason. storeGo starts it after the ACK has left. */
static int storeStart(uint8_t ch, uint16_t dwell, uint16_t secs) {
    if (ch > 13 || (!ch && dwell < 50) || !secs || monLink || scanLink || stState == CYD_MON_RUNNING)
        return CYD_E_RANGE;
    storeFree();
    size_t avail = ESP.getFreeHeap(), big = heap_caps_get_largest_free_block(MALLOC_CAP_8BIT);
    size_t n = avail > MON_RESERVE ? avail - MON_RESERVE : 0;
    if (n > big - (big < MON_BLOCK_KEEP ? big : MON_BLOCK_KEEP)) /* not the whole largest block: the rejoin and the */
        n = big - (big < MON_BLOCK_KEEP ? big : MON_BLOCK_KEEP); /* TCP session of the fetch need a big one too */
    uint8_t *ring = n >= MON_STORE_MIN ? (uint8_t *)malloc(n) : nullptr;
    if (!ring)
        return CYD_E_RANGE;
    portENTER_CRITICAL(&monMux);
    stRing = ring;
    stSize = n;
    portEXIT_CRITICAL(&monMux);
    return 0;
}

static void storeDraw(bool first) {
    Sect timed(CYD_DT_DRAW);
    workerWait();
    if (first)
        tft.fillRect(0, 0, SCREEN_W, barY, TFT_BLACK);
    uint32_t now = millis();
    unsigned left = (int32_t)(stEndAt - now) > 0 ? (stEndAt - now + 999) / 1000 : 0;
    char s[48];
    tft.setTextDatum(MC_DATUM);
    tft.setTextPadding(SCREEN_W); /* each line overwrites the last one's text */
    tft.setTextColor(TFT_YELLOW, TFT_BLACK);
    tft.drawString("Monitoring", SCREEN_W / 2, 40, 4);
    tft.setTextColor(TFT_WHITE, TFT_BLACK);
    snprintf(s, sizeof s, "the picture is back in %u s", left);
    tft.drawString(s, SCREEN_W / 2, 80, 2);
    tft.setTextColor(TFT_LIGHTGREY, TFT_BLACK);
    snprintf(s, sizeof s, "%u frames kept, %u dropped", (unsigned)stFrames, (unsigned)monDrops);
    tft.drawString(s, SCREEN_W / 2, 104, 2);
    snprintf(s, sizeof s, "channel %u, listening only", monCh);
    tft.drawString(s, SCREEN_W / 2, 124, 2);
    tft.drawString("touch the screen to stop", SCREEN_W / 2, 148, 2);
    tft.setTextPadding(0);
}

static void storeGo(uint8_t ch, uint16_t dwell, uint8_t flags, uint16_t secs) {
    stHead = stUsed = stFrames = stFirstUs = 0;
    stState = CYD_MON_RUNNING;
    monRadioOn(); /* the Wi-Fi link drops here */
    monTune(ch, dwell, flags);
    stEndAt = stDrawAt = millis();
    stEndAt += secs * 1000UL;
    storeDraw(true);
}

static void storeEnd(bool restore) { /* the ring stays for MON_FETCH */
    stState = CYD_MON_DONE;
    monRadioOff(restore);
    if (!anyLinked())
        drawWaiting();
    char s[60];
    snprintf(s, sizeof s, "monitor done: %u frames kept for the CardputerZero", (unsigned)stFrames);
    drawStatus(s);
}

static void monitorStop(bool restore) {
    if (stState == CYD_MON_RUNNING)
        return storeEnd(restore);
    if (!monLink)
        return;
    portENTER_CRITICAL(&monMux);
    uint8_t *ring = monRing;
    monRing = nullptr;
    portEXIT_CRITICAL(&monMux);
    free(ring); /* the callback only touches it under monMux: gone for it now */
    monLink = nullptr;
    monRadioOff(restore);
}

static void pollMonitor() {
    if (!monLink && stState != CYD_MON_RUNNING)
        return;
    uint32_t now = millis();
    if (monHop && now - monHopAt >= monDwell) {
        monSetChannel(monCh % 13 + 1);
        monHopAt = now;
    }
    if (stState == CYD_MON_RUNNING) {
        if ((int32_t)(now - stEndAt) >= 0)
            storeEnd(true);
        else if (now - stDrawAt >= 1000) {
            stDrawAt = now;
            storeDraw(false);
        }
        return;
    }
    for (int k = 0; k < 8; k++) { /* a few packets a pass: keys and touches go on meanwhile */
        uint8_t a[CYD_MAX_SEND];
        size_t n = 1;
        a[0] = 0;
        portENTER_CRITICAL(&monMux);
        while (monTail != monHead) {
            const uint8_t *s = monRing + (size_t)monTail * MON_SLOT;
            size_t r = MON_REC + cyd_u16(s + 8);
            if (n + r > sizeof a)
                break;
            memcpy(a + n, s, r);
            n += r;
            a[0]++;
            monTail = (monTail + 1) % MON_SLOTS;
        }
        portEXIT_CRITICAL(&monMux);
        if (!a[0])
            break;
        cpuBusy();
        monSent += a[0];
        send(*monLink, CYD_FRAME, txSeq++, a, n);
    }
    if (now - monStatsAt >= MON_STATS_MS) {
        monStatsAt = now;
        uint32_t v[3] = {monSeen, monSent, monDrops};
        uint8_t a[13];
        a[0] = monCh;
        for (int i = 0; i < 3; i++)
            for (int b = 0; b < 4; b++)
                a[1 + 4 * i + b] = v[i] >> (8 * b);
        send(*monLink, CYD_MON_STATS, txSeq++, a, sizeof a);
    }
}

/* ---- deep sleep ----
 * Backlight off (held low: IO21 floats in deep sleep otherwise), panel in sleep mode, then esp_deep_sleep. Wakes on a
 * touch (the XPT2046's IRQ on IO36) and/or the CardputerZero's next start bit on IO27 (both RTC pins). A wake is a
 * reboot: the Grove wiring and the wake flags survive in RTC memory, and if no host links within WAKE_LINK_MS the
 * CYD goes back to sleep. */
#define WAKE_LINK_MS 30000
RTC_DATA_ATTR static int8_t rtcGroveRx = -1; /* the Grove RX pin that last worked, -1: unknown */
RTC_DATA_ATTR static uint8_t rtcWakeFlags;
static uint32_t sleepAgainAt;                /* after a wake from sleep: back to sleep then, unless linked */
static uint32_t otaSize, otaDone;            /* a firmware update over the link */

static void goSleep(uint8_t flags) {
    workerWait();
    if (tcp.linked)
        delay(50); /* the SLEEP's ACK on its way out */
    monitorStop(false);
    wifiOff();
    rtcWakeFlags = flags;
    rtcGroveRx = grove.txPin >= 0 ? grove.rxPin : rtcGroveRx;
    tft.writecommand(0x10); /* SLPIN */
    ledcDetachPin(BL_PIN);
    pinMode(BL_PIN, OUTPUT);
    digitalWrite(BL_PIN, LOW);
    gpio_hold_en((gpio_num_t)BL_PIN);
    gpio_deep_sleep_hold_en();
    if (flags & CYD_WAKE_TOUCH)
        esp_sleep_enable_ext1_wakeup(1ULL << T_IRQ, ESP_EXT1_WAKEUP_ALL_LOW);
    if ((flags & CYD_WAKE_LINK) && rtcGroveRx == GROVE_A) {
        rtc_gpio_pullup_en((gpio_num_t)GROVE_A);
        esp_sleep_enable_ext0_wakeup((gpio_num_t)GROVE_A, 0); /* a start bit */
    }
    Serial.flush();
    Serial2.flush();
    esp_deep_sleep_start();
}

/* The key bar on or off (HELLO, CYD_BAR); STATUS_Y follows barY, the picture above the bar is left alone. */
static void setBar(bool on) {
    if (on != (barY == BAR_Y)) {
        Sect s(CYD_DT_DRAW);
        barY = on ? BAR_Y : SCREEN_H;
        tft.fillRect(0, BAR_Y, SCREEN_W, BAR_H, TFT_BLACK);
        for (int i = 0; on && i < NKEYS; i++)
            drawKey(i, false);
    }
}

static void handle(Link &l, uint8_t type, uint8_t seq, const uint8_t *p, uint16_t len) {
    l.lastValid = millis();
    groveFound(l);
    if (type != CYD_PING && type != CYD_JPEG && type != CYD_BACKLIGHT && type != CYD_DIAG)
        workerWait(); /* it draws (or may): the worker's picture must be on the screen first */
    switch (type) {
    case CYD_HELLO: {
        uint32_t b = len >= 4 ? (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24 : 0;
        if (!goodBaud(b))
            return nak(l, seq, CYD_E_RANGE);
        bool noBar = len >= 5 && (p[4] & CYD_HELLO_NO_BAR);
        srcH = 0; /* a new link starts 1:1, with keys only */
        zoom = false;
        touchMode = false;
        monitorStop();
        setBar(!noBar);
        uint8_t a[8 + sizeof FW_VERSION] = {CYD_PROTO_VERSION, SCREEN_W & 0xFF, SCREEN_W >> 8, SCREEN_H & 0xFF,
                                            SCREEN_H >> 8, (uint8_t)(barY & 0xFF), (uint8_t)(barY >> 8),
                                            (uint8_t)(CYD_PANEL | (wifiProfile ? CYD_PANEL_WIFI_PROFILE : 0))};
        memcpy(a + 8, FW_VERSION, sizeof FW_VERSION - 1);
        send(l, CYD_HELLO_ACK, seq, a, sizeof a - 1);
        drainOut(l);
        setBaud(l, b); /* not on TCP */
        if (!anyLinked()) {
            Sect s(CYD_DT_DRAW);
            tft.fillRect(0, 0, SCREEN_W, barY, TFT_BLACK);
        }
        l.linked = true;
        active = &l;
        sleepAgainAt = 0; /* a host is here: stay awake */
        return;
    }
    case CYD_PING: { /* counters of this link, then of the other one */
        Link &o = &l == &usb ? grove : usb;
        uint32_t push = pushUs, work = workUs;
        uint16_t e[20] = {l.errFrame, l.errFifo, l.errBuffer, l.errOther, l.pktOk, l.pktBadCrc, l.pktPartial,
                          o.errFrame, o.errFifo, o.errBuffer, o.errOther, o.pktOk, o.pktBadCrc, o.pktPartial,
                          (uint16_t)l.busyUs, (uint16_t)(l.busyUs >> 16), (uint16_t)push, (uint16_t)(push >> 16),
                          (uint16_t)work, (uint16_t)(work >> 16)};
        return send(l, CYD_PONG, seq, (const uint8_t *)e, sizeof e);
    }
    case CYD_ZRECT: {
        if (len < 8)
            return nak(l, seq, CYD_E_LENGTH);
        uint16_t x = cyd_u16(p), y = cyd_u16(p + 2), w = cyd_u16(p + 4), h = cyd_u16(p + 6);
        if (!w || !h || x + w > SCREEN_W || y + h > SCREEN_H || (uint32_t)w * h > CYD_MAX_RECT_PIX)
            return nak(l, seq, CYD_E_RANGE);
        uint32_t t0 = micros();
        size_t in = len - 8, out = (size_t)w * h * 2;
        tinfl_status st;
        {
            Sect s(CYD_DT_ZLIB);
            tinfl_init(&inflater);
            st = tinfl_decompress(&inflater, p + 8, &in, (uint8_t *)pix, (uint8_t *)pix, &out,
                                  TINFL_FLAG_PARSE_ZLIB_HEADER | TINFL_FLAG_USING_NON_WRAPPING_OUTPUT_BUF);
        }
        if (st != TINFL_STATUS_DONE || out != (size_t)w * h * 2)
            return nak(l, seq, CYD_E_RLE);
        uint32_t t1 = micros();
        {
            Sect s(CYD_DT_DRAW);
            drawPix(x, y, w, h, pix); /* blocking: measured faster than pushImageDMA for these big blocks */
        }
        pushUs += micros() - t1;
        l.busyUs += micros() - t0;
        return reply(l, CYD_ACK, seq);
    }
    case CYD_JPEG: {
        if (len < 6)
            return nak(l, seq, CYD_E_LENGTH);
        uint16_t x = cyd_u16(p), y = cyd_u16(p + 2);
        if (x >= SCREEN_W || y >= barY)
            return nak(l, seq, CYD_E_RANGE);
        uint32_t t0 = micros();
        Sect s(CYD_DT_JPEG);
        const uint8_t *data = p + 4;
        size_t n = len - 4;
        if (workerBusy && jobBuf && n <= JOB_BUF) {
            /* 0.15.3: a picture over the worker's (the next frame's top band) waits for it anyway; then the worker
             * takes it too, and this core goes on to the bottom band (before, it decoded this one itself, the worker
             * idle, and the two swapped bands every frame) */
            if (jPrepare(&jMain, data, n, x, y) != JDR_OK)
                return nak(l, seq, CYD_E_RLE);
            if (overlaps(jMain, jWork))
                workerWait();
        }
        if (!workerBusy && jobBuf && n <= JOB_BUF) { /* core 0 takes it; we go on receiving */
            memcpy(jobBuf, data, n);
            if (jPrepare(&jWork, jobBuf, n, x, y) != JDR_OK)
                return nak(l, seq, CYD_E_RLE);
            workerStart();
            l.busyUs += micros() - t0;
            return reply(l, CYD_ACK, seq);
        }
        if (jPrepare(&jMain, data, n, x, y) != JDR_OK) /* here, beside the worker */
            return nak(l, seq, CYD_E_RLE);
        if (workerBusy && overlaps(jMain, jWork))
            workerWait();
        JRESULT r = jd_decomp(&jMain.jd, jOut, 0);
        l.busyUs += micros() - t0;
        if (r != JDR_OK)
            return nak(l, seq, CYD_E_RLE);
        return reply(l, CYD_ACK, seq);
    }
    case CYD_RECT:
    case CYD_FILL: {
        if (len < 8)
            return nak(l, seq, CYD_E_LENGTH);
        uint16_t x = cyd_u16(p), y = cyd_u16(p + 2), w = cyd_u16(p + 4), h = cyd_u16(p + 6);
        if (!w || !h || x + w > SCREEN_W || y + h > SCREEN_H)
            return nak(l, seq, CYD_E_RANGE);
        if (type == CYD_FILL) {
            if (len != 10)
                return nak(l, seq, CYD_E_LENGTH);
            Sect s(CYD_DT_DRAW);
            drawFill(x, y, w, h, cyd_u16(p + 8));
            return reply(l, CYD_ACK, seq);
        }
        if ((uint32_t)w * h > CYD_MAX_RECT_PIX)
            return nak(l, seq, CYD_E_RANGE);
        uint32_t t0 = micros();
        if (cyd_rle_decode(p + 8, len - 8, pix, (size_t)w * h))
            return nak(l, seq, CYD_E_RLE);
        {
            Sect s(CYD_DT_DRAW);
            drawPix(x, y, w, h, pix);
        }
        l.busyUs += micros() - t0;
        return reply(l, CYD_ACK, seq);
    }
    case CYD_VIEW: { /* u16 source height to fill the whole picture area with (0 = 1:1), [u8 mode: 0 stretch, 1 zoom] */
        if (len != 2 && len != 3)
            return nak(l, seq, CYD_E_LENGTH);
        uint16_t v = cyd_u16(p);
        if (v > barY)
            return nak(l, seq, CYD_E_RANGE);
        srcH = v;
        zoom = v && len == 3 && p[2] == 1;
        zoomOff = zoom ? ((int32_t)SCREEN_W * barY / v - SCREEN_W) / 2 : 0;
        return reply(l, CYD_ACK, seq);
    }
    case CYD_BACKLIGHT:
        if (len != 1)
            return nak(l, seq, CYD_E_LENGTH);
        setBacklight(p[0]);
        return reply(l, CYD_ACK, seq);
    case CYD_STATUS: {
        char text[61];
        uint16_t n = len < 60 ? len : 60;
        memcpy(text, p, n);
        text[n] = 0;
        drawStatus(text);
        return reply(l, CYD_ACK, seq);
    }
    case CYD_WIFI_SET: {
        int e = wifiSet(p, len);
        if (e)
            return nak(l, seq, e);
        reply(l, CYD_ACK, seq);
        if (restartPending) { /* the other memory profile: the host expects the link to drop and links again */
            drainOut(l);
            delay(l.ser ? 20 : 200); /* TCP: the ACK leaves first */
            ESP.restart();
        }
        return;
    }
    case CYD_WIFI_GET:
        return wifiInfo(l, seq);
    case CYD_SCAN: {
        if (len != 3)
            return nak(l, seq, CYD_E_LENGTH);
        uint16_t ms = cyd_u16(p + 1);
        if (p[0] != CYD_SCAN_WIFI || !ms)
            return nak(l, seq, CYD_E_RANGE);
        int e = scanStart(l, ms);
        return e ? nak(l, seq, e) : reply(l, CYD_ACK, seq);
    }
    case CYD_MONITOR: {
        bool store = len >= 5 && p[0] && (p[4] & CYD_MON_STORE);
        if (len < 1 || (p[0] && len != (store ? 7u : 5u)))
            return nak(l, seq, CYD_E_LENGTH);
        if (!p[0]) {
            monitorStop();
            return reply(l, CYD_ACK, seq);
        }
        if (store) { /* 0.12: off the network, kept here; over any link, Wi-Fi too */
            int e = storeStart(p[1], cyd_u16(p + 2), cyd_u16(p + 5));
            if (e)
                return nak(l, seq, e);
            reply(l, CYD_ACK, seq);
            drainOut(l);
            if (!l.ser)
                delay(200); /* TCP: the ACK leaves before the network goes */
            return storeGo(p[1], cyd_u16(p + 2), p[4], cyd_u16(p + 5));
        }
        int e = monitorStart(l, p[1], cyd_u16(p + 2), p[4]);
        return e ? nak(l, seq, e) : reply(l, CYD_ACK, seq);
    }
    case CYD_MON_INFO: {
        uint32_t v[4] = {stFrames, stState ? (uint32_t)monDrops : 0, (uint32_t)stSize, stFirstUs};
        uint8_t a[17];
        for (int i = 0; i < 4; i++)
            for (int b = 0; b < 4; b++)
                a[(i < 3 ? 4 * i : 13) + b] = v[i] >> (8 * b);
        a[12] = stState;
        return send(l, CYD_MON_INFO_R, seq, a, sizeof a);
    }
    case CYD_BAR: /* u8 on: the key bar without a HELLO; VIEW, touch mode and the picture stay */
        if (len < 1)
            return nak(l, seq, CYD_E_RANGE);
        setBar(p[0] != 0);
        return reply(l, CYD_ACK, seq);
    case CYD_DIAG: { /* DIAG_R (cydproto.h); "since the last DIAG" starts again */
        uint8_t a[CYD_DIAG_LEN] = {7, (uint8_t)esp_reset_reason()}; /* the format: cydproto.h */
        put32(a + 2, bootCount);
        put32(a + 6, millis());
        put32(a + 10, maxMs);
        a[14] = maxTag;
        put32(a + 15, recentMs);
        a[19] = recentTag;
        put32(a + 20, wifiDrops);
        a[24] = wifiDropReason;
        put32(a + 25, gapMs);
        put32(a + 29, recentGapMs);
        put32(a + 33, ESP.getFreeHeap());
        put32(a + 37, ESP.getMinFreeHeap());
        put32(a + 41, prevMinHeap);
        a[45] = crashState; /* the rest stays 0 without a crash */
        if (crashState == 1) {
            put32(a + 46, crash.exc_pc);
            put32(a + 50, crash.ex_info.exc_cause);
            put32(a + 54, crash.ex_info.exc_vaddr);
            memcpy(a + 58, crash.exc_task, 16);
            uint32_t depth = crash.exc_bt_info.depth < 16 ? crash.exc_bt_info.depth : 16;
            a[74] = depth;
            a[75] = crash.exc_bt_info.corrupted;
            for (uint32_t i = 0; i < depth; i++)
                put32(a + 76 + 4 * i, crash.exc_bt_info.bt[i]);
        }
        put32(a + 140, heap_caps_get_largest_free_block(MALLOC_CAP_8BIT));
        a[144] = uartRefused;
        a[145] = wifiProfile;
        put32(a + 146, bootLargest);
        put32(a + 150, (uint32_t)connectErr);
        put32(a + 154, beginAt);
        put32(a + 158, staEventAt);
        a[162] = staEvent;
        a[163] = wifiOn ? (uint8_t)WiFi.status() : 255;
        a[164] = (uint8_t)staRestarts;
        a[165] = staRestarts >> 8;
        put32(a + 166, millis() - tagSince);
        for (int i = 0; i < 16; i++)
            put32(a + 170 + 4 * i, tagUs[i]);
        memset(tagUs, 0, sizeof tagUs);
        tagSince = millis();
        recentMs = recentTag = 0;
        recentGapMs = 0;
        return send(l, CYD_DIAG_R, seq, a, sizeof a);
    }
    case CYD_MON_FETCH: { /* whole records from offset (bytes past the oldest), as many as fit */
        if (len != 4)
            return nak(l, seq, CYD_E_LENGTH);
        uint32_t off = (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24, o = off;
        if (stState != CYD_MON_DONE || off > stUsed)
            return nak(l, seq, CYD_E_RANGE);
        uint8_t a[CYD_MAX_SEND];
        size_t n = 5;
        while (o < stUsed) {
            size_t r = MON_REC + stCapAt(stAt(o));
            if (n + r > sizeof a)
                break;
            stRead(stAt(o), a + n, r);
            n += r;
            o += r;
        }
        memcpy(a, p, 4);
        a[4] = o < stUsed;
        return send(l, CYD_MON_DATA, seq, a, n);
    }
    case CYD_TOUCH_MODE:
        if (len != 1)
            return nak(l, seq, CYD_E_LENGTH);
        touchMode = p[0] != 0;
        return reply(l, CYD_ACK, seq);
    case CYD_SLEEP:
        reply(l, CYD_ACK, seq);
        drainOut(l);
        goSleep(len ? p[0] : 0);
        return; /* not reached */
    case CYD_OTA_BEGIN: { /* the image goes to the other app slot; the running one stays until END checks out */
        if (len != 36)
            return nak(l, seq, CYD_E_LENGTH);
        uint32_t size = (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
        char md5[33];
        memcpy(md5, p + 4, 32);
        md5[32] = 0;
        workerWait();
        Sect s(CYD_DT_FLASH);
        if (Update.isRunning())
            Update.abort();
        if (!Update.begin(size) || !Update.setMD5(md5))
            return nak(l, seq, CYD_E_RANGE);
        otaSize = size;
        otaDone = 0;
        drawStatus("updating the firmware...");
        return reply(l, CYD_ACK, seq);
    }
    case CYD_OTA_DATA: {
        if (len < 5 || !Update.isRunning())
            return nak(l, seq, CYD_E_LENGTH);
        uint32_t off = (uint32_t)p[0] | p[1] << 8 | p[2] << 16 | (uint32_t)p[3] << 24;
        if (off != otaDone) /* a resend of a chunk already written: fine, say so */
            return off < otaDone ? reply(l, CYD_ACK, seq) : nak(l, seq, CYD_E_RANGE);
        size_t wrote;
        {
            Sect s(CYD_DT_FLASH);
            wrote = Update.write((uint8_t *)p + 4, len - 4);
        }
        if (wrote != (size_t)(len - 4))
            return nak(l, seq, CYD_E_RLE);
        otaDone += len - 4;
        uint32_t pct = (uint64_t)otaDone * 100 / (otaSize ? otaSize : 1);
        if (pct / 10 != (uint64_t)(otaDone - (len - 4)) * 100 / (otaSize ? otaSize : 1) / 10) {
            char s[40];
            snprintf(s, sizeof s, "updating the firmware... %u%%", (unsigned)pct);
            drawStatus(s);
        }
        return reply(l, CYD_ACK, seq);
    }
    case CYD_OTA_END:
        if (!Update.isRunning() || otaDone != otaSize || !Update.end()) { /* end() checks the size and the MD5 */
            Update.abort();
            drawStatus("firmware update failed: still the old one");
            return nak(l, seq, CYD_E_RLE);
        }
        reply(l, CYD_ACK, seq);
        drawStatus("firmware updated: restarting...");
        drainOut(l);
        delay(l.ser ? 0 : 200); /* TCP: the ACK leaves before the restart cuts Wi-Fi */
        delay(300);
        ESP.restart();
        return; /* not reached */
    default:
        return nak(l, seq, CYD_E_TYPE);
    }
}

/* another link that shares l's packet buffer is half-way through a packet (only one is used at a time: this keeps
 * noise on an idle one from spoiling the other's packet) */
static bool bufBusy(const Link &l) {
    for (const Link *o : {&usb, &grove, &tcp})
        if (o != &l && o->rx == l.rx && o->parser.state && millis() - o->lastByte <= PARTIAL_MS)
            return true;
    return false;
}

static void pollLink(Link &l) {
    static uint8_t chunk[2048]; /* 0.15.7: was 256 on the stack; each TCP read is a socket call (6.5 ms a frame) */
    int n;
    for (;;) {
        if (l.ser) {
            if ((n = l.ser->available()) <= 0)
                break;
            n = (int)l.ser->readBytes(chunk, n < (int)sizeof chunk ? n : (int)sizeof chunk);
        } else if ((n = tcpRead(chunk, sizeof chunk)) <= 0)
            break;
        cpuBusy();
        if (bufBusy(l)) { /* dropped: the host resends what was meant */
            l.parser.state = 0;
            continue;
        }
        l.lastByte = millis();
        for (int i = 0; i < n; i++) {
            int r = cyd_feed(&l.parser, chunk[i]);
            if (r == CYD_PACKET) {
                l.pktOk++;
                handle(l, l.parser.type, l.parser.seq, l.rx, l.parser.len);
            } else if (r == CYD_BADCRC) {
                l.pktBadCrc++;
                if (!l.probe || l.txPin >= 0)
                    nak(l, l.parser.seq, CYD_E_CRC);
            }
        }
    }
    uint32_t now = millis();
    if (l.parser.state && now - l.lastByte > PARTIAL_MS) {
        l.parser.state = 0; /* half a packet that never finished: listen for the next one */
        l.pktPartial++;
    }
    if ((l.linked || l.baud != BASE_BAUD) && now - l.lastValid > IDLE_MS) {
        setBaud(l, BASE_BAUD);
        l.parser.state = 0;
        groveRelease(l);
        if (l.linked)
            unlink(l);
    }
    if (l.probe && l.txPin < 0 && now - l.lastSwap > PROBE_MS && (int32_t)(now - l.keepPinUntil) >= 0) {
        /* not heard yet: listen on the other pin */
        l.rxPin = l.rxPin == GROVE_A ? GROVE_B : GROVE_A;
        l.ser->setPins(l.rxPin, -1);
        l.lastSwap = now;
    }
}

static void sendKey(uint8_t id, bool down) {
    uint8_t k[2] = {id, down};
    if (active)
        send(*active, CYD_KEY, txSeq++, k, 2);
}

static void sendTouch(uint16_t x, uint16_t y, bool down) {
    uint8_t p[5] = {(uint8_t)x, (uint8_t)(x >> 8), (uint8_t)y, (uint8_t)(y >> 8), down};
    touchX = x;
    touchY = y;
    touchSentAt = millis();
    if (active)
        send(*active, CYD_TOUCH, txSeq++, p, 5);
}

static void pollTouch() {
    uint32_t now = millis();
    if (now - lastPoll < 15)
        return;
    lastPoll = now;
    if (ts.touched()) {
        cpuBusy();
        TS_Point t = ts.getPoint();
        int x = constrain(map(t.x, TOUCH_X_MIN, TOUCH_X_MAX, 0, SCREEN_W), 0, SCREEN_W - 1);
        int y = constrain(map(t.y, TOUCH_Y_MIN, TOUCH_Y_MAX, 0, SCREEN_H), 0, SCREEN_H - 1);
        lastTouch = now;
        if (stState == CYD_MON_RUNNING) { /* a stored monitor: a touch ends it early (then rejoins) */
            pressed = NKEYS;
            storeEnd(true);
            return;
        }
        if (pressed == TOUCHING) { /* a move: at most every 30 ms */
            if ((x != touchX || y != touchY) && now - touchSentAt >= 30)
                sendTouch(x, y, true);
            return;
        }
        if (pressed >= 0)
            return;
        if (active && blLevel == 0) { /* screen dark: wake the CardputerZero instead of pressing a key */
            pressed = NKEYS;
            sendKey(CYD_K_WAKE, true);
            sendKey(CYD_K_WAKE, false);
        } else if (touchMode && active && y < barY) {
            pressed = TOUCHING;
            sendTouch(x, y, true);
        } else if (y >= BAR_Y) {
            pressed = min(x / KEY_W, NKEYS - 1);
            if (barY == BAR_Y)
                drawKey(pressed, true);
            sendKey(keyIds[pressed], true);
        } else if (!anyLinked()) {
            char s[48];
            snprintf(s, sizeof s, "touch %d,%d (raw %d,%d)", x, y, t.x, t.y);
            drawStatus(s);
        }
    } else if (pressed >= 0 && now - lastTouch > 60) {
        if (pressed < NKEYS) {
            if (barY == BAR_Y)
                drawKey(pressed, false);
            sendKey(keyIds[pressed], false);
        } else if (pressed == TOUCHING)
            sendTouch(touchX, touchY, false);
        pressed = -1;
    }
}

void setup() {
    {
        Preferences d; /* DIAG's boot count */
        d.begin("cyddiag", false);
        bootCount = d.getUInt("boots", 0) + 1;
        d.putUInt("boots", bootCount);
        d.end();
    }
    prevMinHeap = rtcHeapMagic == HEAP_MAGIC ? rtcMinHeap : 0;
    rtcHeapMagic = HEAP_MAGIC;
    rtcMinHeap = ESP.getMinFreeHeap();
    WiFi.onEvent([](WiFiEvent_t e, WiFiEventInfo_t info) {
        if (e < ARDUINO_EVENT_WIFI_STA_START || e > ARDUINO_EVENT_WIFI_STA_LOST_IP)
            return; /* not the station's */
        staEvent = e;
        staEventAt = millis() | 1;
        if (e != ARDUINO_EVENT_WIFI_STA_DISCONNECTED || !wifiOn) /* !wifiOn: our own disconnect (wifiOff) */
            return;
        wifiDropReason = info.wifi_sta_disconnected.reason;
        wifiDrops++;
    });
    WiFi.persistent(false); /* the network lives in our NVS ("cydwifi"): no flash write (that can fail) per begin */
    gpio_hold_dis((gpio_num_t)BL_PIN); /* held low through a deep sleep */
    gpio_deep_sleep_hold_dis();
    rtc_gpio_deinit((gpio_num_t)GROVE_A); /* an ext0 wake leaves IO27 an RTC pin: back to the GPIO matrix */
    /* ---- memory profiles (0.13) ----
     * There is no PSRAM, and Wi-Fi + lwIP take ~55 KB of heap once the radio is on. With the buffers sized for picture
     * bursts at 2.5 Mbaud on Grove the largest free block then fell to ~1 KB and the TCP link couldn't be served.
     *   CABLE (no network saved, or saved with KEEP_OFF): as before. Grove: 32 KB UART ring + its own 26 KB packet
     *     buffer, room for two pieces queued behind the ones the cores are decoding (the worker's are acknowledged as
     *     soon as copied); JPEGs also decoded on core 0 (16 KB job copy, a second 10 KB strip, an 8 KB task stack).
     *     USB (~50 KB/s): an 8 KB ring in both profiles.
     *   WIFI (a network saved with the radio on): the cables are control and fallback links, used stop and wait (the host
     *     sees CYD_PANEL_WIFI_PROFILE): Grove gets an 8 KB ring and shares rxUsb (the USB/TCP packet buffer: one link
     *     is used at a time, see bufBusy); ~84 KB more heap for Wi-Fi and TCP. The host also keeps cable packets to
     *     ~6 KB then, well inside the 8 KB ring. JPEGs are decoded on both cores here too (0.15.2): with Wi-Fi up this
     *     profile left ~130 KB free (largest block ~80 KB), room for the worker's ~34 KB; each frame's two bands then
     *     decode at once. Without the room (a malloc fails) core 1 decodes alone, as before.
     * The profile is read from NVS here; a WIFI_SET that changes it restarts the CYD. */
    wifiProfile = profileBoot();
    size_t groveRing = wifiProfile ? 8192 : 32768;
    usb.ser->setRxBufferSize(8192);
    grove.ser->setRxBufferSize(groveRing);
    grove.rx = wifiProfile ? rxUsb : (uint8_t *)malloc(CYD_MAX_PAYLOAD); /* at boot the heap has room */
    for (Link *l : links) {
        l->baud = BASE_BAUD;
        l->txPin = -1;
        cyd_parser_init(&l->parser, l->rx, CYD_MAX_PAYLOAD);
    }
    beginOnCore0(&Serial, BASE_BAUD, -1, -1, 8192);
    pinMode(GROVE_A, INPUT_PULLUP);
    pinMode(GROVE_B, INPUT_PULLUP);
    grove.rxPin = GROVE_A;
    beginOnCore0(&Serial2, BASE_BAUD, GROVE_A, -1, groveRing); /* listen only: TX is routed once the host is heard */
    watchErrors(usb);
    watchErrors(grove);

    tft.init();
    tft.setRotation(CYD_ROTATION);
    tft.setSwapBytes(true); /* pixels arrive little-endian, as the framebuffer holds them */
    jobBuf = (uint8_t *)malloc(JOB_BUF); /* without these every JPEG is decoded on core 1 */
    jWork.strip = (uint16_t *)malloc(SCREEN_W * 16 * 2); /* without it jOut pushes block by block */
    jMain.strip = (uint16_t *)malloc(SCREEN_W * 16 * 2);
    tftLock = xSemaphoreCreateMutex();
    jobReady = xSemaphoreCreateBinary();
    jobDone = xSemaphoreCreateBinary();
    if (jobBuf)
        xTaskCreatePinnedToCore(workerTask, "jpeg0", 8192, nullptr, 2, nullptr, 0); /* decode + display push: deep */
    ledcSetup(BL_CH, 5000, 8);
    ledcAttachPin(BL_PIN, BL_CH);
    ledcWrite(BL_CH, 0);
    setBacklight(BOOT_BL); /* fades up from dark: no current step at power-on */
    lastWork = millis();

    touchSpi.begin(T_CLK, T_MISO, T_MOSI, T_CS);
    ts.begin(touchSpi);
    ts.setRotation(CYD_ROTATION);

    tft.fillScreen(TFT_BLACK);
    for (int i = 0; i < NKEYS; i++)
        drawKey(i, false);
    drawWaiting();

    esp_sleep_wakeup_cause_t why = esp_sleep_get_wakeup_cause();
    if (why == ESP_SLEEP_WAKEUP_EXT0 || why == ESP_SLEEP_WAKEUP_EXT1) {
        sleepAgainAt = millis() + WAKE_LINK_MS;
        if (rtcGroveRx >= 0) { /* the wiring is known: listen there, and talk at once */
            grove.rxPin = rtcGroveRx;
            grove.ser->setPins(grove.rxPin, -1);
            grove.keepPinUntil = millis() + KEEP_PIN_MS;
            if (why == ESP_SLEEP_WAKEUP_EXT1)
                groveFound(grove);
        }
        if (why == ESP_SLEEP_WAKEUP_EXT1) { /* woken by a touch: tell the host, so it wakes the CardputerZero */
            uint8_t k[2] = {CYD_K_WAKE, 1};
            for (int d = 1; d >= 0; d--) {
                k[1] = d;
                send(usb, CYD_KEY, txSeq, k, 2);
                if (grove.txPin >= 0)
                    send(grove, CYD_KEY, txSeq, k, 2);
                txSeq++;
            }
            drawStatus("woken by touch: waking the CardputerZero...");
        }
    }
    crashRead(); /* before Wi-Fi: the erase (up to the partition's 64 KB) is done by then */
    bootLargest = heap_caps_get_largest_free_block(MALLOC_CAP_8BIT);
    wifiBoot();
}

void loop() {
    uint32_t t0 = micros();
    diagGap(t0);
    passTagUs = sectChild = 0;
    passTag = CYD_DT_OTHER;
    {
        Sect s(CYD_DT_UART);
        for (Link *l : links)
            pollLink(*l);
    }
    pollTcp();
    {
        Sect s(CYD_DT_SCAN);
        pollScan();
    }
    {
        Sect s(CYD_DT_MONITOR);
        pollMonitor();
    }
    {
        Sect s(CYD_DT_TOUCH);
        pollTouch();
    }
    fadeBacklight();
    if (sleepAgainAt && !anyLinked() && pressed < 0 && (int32_t)(millis() - sleepAgainAt) >= 0)
        goSleep(rtcWakeFlags); /* woken, but no host came: back to sleep */
    if (!slowCpu && !workerBusy && pressed < 0 && millis() - lastWork > IDLE_SLOW_MS) {
        setCpuFrequencyMhz(80);
        slowCpu = true;
    }
    diagPass(micros() - t0); /* not the idle delay below */
    rtcMinHeap = ESP.getMinFreeHeap();
    if (slowCpu)
        delay(2); /* let the idle task wait for interrupts; received bytes wait in the UART buffers meanwhile */
}
