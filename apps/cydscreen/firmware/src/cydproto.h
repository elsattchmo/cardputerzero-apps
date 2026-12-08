/*
 * cydscreen wire protocol, the CYD half (host/cydscreen.py is the other half). Plain C, no Arduino, so
 * tests/proto_harness.c checks it against the Python encoder on a PC.
 *
 * Every packet, both directions:
 *   0xC5, type, seq, len (u16 LE), payload[len], crc (u16 LE)
 * crc is CRC-16/XMODEM (poly 0x1021, init 0) over type, seq, len and payload: Python's binascii.crc_hqx(x, 0).
 * Replies carry the seq of the packet they answer.
 *
 * Pixels are RGB565, little-endian, as the CardputerZero's framebuffer holds them. RECT pixels are RLE tokens:
 *   0x80 | (n-1), colour (2 bytes)      a run of n (1..128) pixels of one colour
 *   n-1, n colours (2n bytes)           n (1..128) literal pixels
 */
#ifndef CYDPROTO_H
#define CYDPROTO_H

#include <stddef.h>
#include <stdint.h>

#define CYD_PROTO_VERSION 1
#define CYD_SOF 0xC5
#define CYD_OVERHEAD 7           /* SOF, type, seq, len16 ... crc16 */
#define CYD_MAX_RECT_PIX (320 * 40)
#define CYD_MAX_PAYLOAD 26000    /* a 320x40 RECT of worst-case RLE is 25708 bytes */

/* host -> CYD */
#define CYD_HELLO 0x01      /* u32 baud to switch to after the reply, [u8 flags] -> HELLO_ACK */
#define CYD_HELLO_NO_BAR 1  /* HELLO flag (firmware 0.7): no touch-key bar, the picture area is the whole screen */
#define CYD_PANEL_WIFI_PROFILE 2 /* HELLO_ACK panel byte, bit 1 (firmware 0.13): the WIFI memory profile (a network saved
                                    with the radio on). The cables then have small receive buffers: stop and wait. A
                                    WIFI_SET that changes the profile restarts the CYD after its ACK. */
#define CYD_PING 0x02       /*                                                  -> PONG */
#define CYD_RECT 0x03       /* x, y, w, h (u16 each), RLE pixels                -> ACK */
#define CYD_FILL 0x04       /* x, y, w, h, colour (u16 each)                    -> ACK */
#define CYD_BACKLIGHT 0x05  /* u8 level, 0 = off, 255 = full                    -> ACK */
#define CYD_STATUS 0x06     /* text for the line above the touch keys (<= 60 B) -> ACK */
#define CYD_ZRECT 0x07      /* x, y, w, h (u16 each), zlib stream of the RGB565 LE pixels  -> ACK */
#define CYD_JPEG 0x08       /* x, y (u16 each), a baseline JPEG file                       -> ACK */
#define CYD_SLEEP 0x09      /* u8 wake flags (CYD_WAKE_*): deep sleep after the ACK         -> ACK */

/* firmware update over the link (the other app slot; booted only if the image and its MD5 check out) */
#define CYD_OTA_BEGIN 0x0A  /* u32 size, 32 chars MD5 (hex)                                -> ACK */
#define CYD_OTA_DATA 0x0B   /* u32 offset, bytes (in order)                                -> ACK */
#define CYD_OTA_END 0x0C    /* (nothing): check, switch slots, restart after the ACK       -> ACK */
#define CYD_VIEW 0x0D       /* u16 source height (0.7.1): that tall fills the area (0 = 1:1); [u8 0 stretch, 1 zoom (0.7.2)] -> ACK */

/* Wi-Fi link (firmware 0.8): the CYD joins a network and serves the same packets over TCP on CYD_TCP_PORT, one
 * client at a time. The client sends the CYD_TOKEN_LEN-byte token first; a wrong one closes the connection. */
#define CYD_WIFI_SET 0x0E   /* u8 ssid_len, ssid, u8 pass_len, pass, token[16] [, u8 flags]: saved (NVS), joined; ssid_len 0 = forget, Wi-Fi off -> ACK */
#define CYD_WIFI_KEEP_OFF 1 /* WIFI_SET flag: save the network but leave the radio off, now and at boot (WIFI_INFO: OFF, ssid kept) */
#define CYD_WIFI_GET 0x0F   /*                                                  -> WIFI_INFO */
#define CYD_TCP_PORT 23456  /* advertised by mDNS as _cydscreen._tcp, host name cyd-<last 3 MAC bytes, hex> */
#define CYD_TOKEN_LEN 16
#define CYD_WIFI_OFF 0      /* WIFI_INFO states */
#define CYD_WIFI_CONNECTING 1
#define CYD_WIFI_CONNECTED 2

/* the CYD's own radio and raw touch (firmware 0.9) */
#define CYD_SCAN 0x10       /* u8 what (CYD_SCAN_WIFI), u16 max ms per channel: ACK at once, SCAN_RESULTs when done -> ACK */
#define CYD_TOUCH_MODE 0x11 /* u8 1 on, 0 off: touches in the picture area go as TOUCH, not keys (off again at HELLO) -> ACK */
#define CYD_SCAN_WIFI 1
#define CYD_MAX_REPLY 256   /* the longest SCAN_RESULT */

/* Wi-Fi monitor mode (firmware 0.10): listen only, nothing is ever transmitted. While it runs the station is
 * disconnected (the Wi-Fi link drops; it comes back when the monitor stops). Not over the Wi-Fi link itself (NAK;
 * see CYD_MON_STORE for that). It stops at MONITOR off, a HELLO, when its link goes idle, a WIFI_SET, or sleep. */
#define CYD_MONITOR 0x12    /* u8 on, u8 channel (0 = hop 1..13), u16 dwell ms per channel (hop), u8 flags -> ACK */
#define CYD_MON_FULL 1      /* MONITOR flag: frames up to CYD_MON_SNAP bytes; else headers only (the MAC header, and
                               for management frames the first CYD_MON_MGMT_BODY bytes of the body: SSIDs, IEs) */
#define CYD_MON_SNAP 256
#define CYD_MON_MGMT_BODY 128
#define CYD_MAX_SEND 272    /* the longest packet the CYD sends: a FRAME (or MON_DATA) with one CYD_MON_SNAP-byte frame */

/* Stored monitor (firmware 0.12), for a CYD whose only link is Wi-Fi: MONITOR with CYD_MON_STORE and a trailing
 * u16 seconds (7 bytes) is allowed over any link, also Wi-Fi. After the ACK the CYD leaves its network, hops/listens
 * for that long keeping the frames (FRAME's record format) in a heap ring sized at start (free heap less a 40 KB
 * reserve; the oldest go when it is full, counted as dropped), shows "Monitoring" with a countdown and live counts,
 * then rejoins. A touch on its screen, MONITOR off, a HELLO, WIFI_SET or sleep end it early. The ring stays until the
 * next MONITOR on or a reboot (a HELLO doesn't free it), so a fetch can be repeated after a lost link. Listen only. */
#define CYD_MON_STORE 2     /* MONITOR flag */
#define CYD_MON_FETCH 0x15  /* u32 offset (0, then each reply's offset + its records' bytes) -> MON_DATA; NAK unless done */
#define CYD_MON_INFO 0x16   /*                                                  -> MON_INFO_R */
#define CYD_MON_NONE 0      /* MON_INFO_R states */
#define CYD_MON_RUNNING 1
#define CYD_MON_DONE 2
/* (0x13, 0x14 and 0x8B were the dropped NET packets: not reused) */

/* Diagnostics (firmware 0.12.1): why it last restarted, how long its main loop stalled and doing what, Wi-Fi drops.
 * Older firmware NAKs it (CYD_E_TYPE). Draws nothing. */
#define CYD_DIAG 0x17       /*                                                  -> DIAG_R */
/* Key bar on or off without a HELLO (firmware 0.15.10): u8 on (0: the picture area is the whole screen). VIEW, touch
 * mode and the picture above the bar are left alone. Older firmware NAKs it (CYD_E_TYPE). */
#define CYD_BAR 0x18        /* u8 on                                            -> ACK */
/* DIAG_R, little-endian, 166 bytes (format 6; formats 1-5 were the first 25, 33, 140, 145, 150 bytes; later fields
 * only ever appended):
 *   u8 format (6), u8 reset reason (esp_reset_reason_t: 1 power-on, 3 software, 4 panic, 5 int. watchdog, 6 task
 *   watchdog, 7 other watchdog, 8 deep sleep, 9 brownout), u32 boots (NVS counter, this one included), u32 uptime ms,
 *   u32 longest main-loop pass ms since boot, u8 its tag (CYD_DT_*), u32 longest pass ms since the last DIAG, u8 its
 *   tag, u32 Wi-Fi disconnects since boot, u8 the last one's reason (wifi_err_reason_t, 0 none),
 *   u32 longest ms between two passes (from the end of one to the start of the next: the idle delay, a starved
 *   loop task) since boot, u32 the same since the last DIAG,
 *   (format 3, 0.12.2) u32 free heap now, u32 lowest free heap since boot, u32 lowest free heap of the boot before
 *   (kept in RTC memory through a panic reset; 0 unknown), then the last crash from the core dump partition (read at
 *   boot, then erased): u8 state (0 none, 1 below, 2 a dump that couldn't be read), u32 exception PC, u32 EXCCAUSE,
 *   u32 EXCVADDR, char task[16] (NUL-padded), u8 backtrace depth (<= 16), u8 backtrace corrupted, u32 backtrace[16],
 *   (format 4, 0.12.3) u32 largest free heap block now, u8 UART begins refused for lack of heap,
 *   (format 5, 0.13) u8 memory profile (0 cable, 1 Wi-Fi), u32 largest free heap block at boot before Wi-Fi started,
 *   (format 6, 0.14.1) the station: i32 esp_wifi_connect's result at the last begin (esp_err_t, 0 ok; 0x3001 + n
 *   the Wi-Fi errors; -1 no SSID, so no connect), u32 uptime ms of that begin (0 none), u32 uptime ms of the last station event (0 none),
 *   u8 that event (arduino_event_id_t: 2 start, 3 stop, 4 connected, 5 disconnected, 7 got IP), u8 WiFi.status()
 *   (wl_status_t: 0 idle, 1 no SSID, 3 connected, 4 connect failed, 5 lost, 6 disconnected, 255 off), u16 station
 *   restarts by the join watchdog (no event for CYD_JOIN_QUIET_MS after a begin),
 *   (format 7, 0.15.6) u32 ms since the last DIAG, then u32 us[16]: the main loop's time in each tag (CYD_DT_*) over
 *   that window, each part's own time without the parts timed inside it; OTHER is only what was timed as such */
#define CYD_JOIN_QUIET_MS 15000
#define CYD_DIAG_R 0x8F
#define CYD_DIAG_LEN 234
/* tags: the part of the pass that took the longest by itself (a nested part's time is its own, not its caller's) */
#define CYD_DT_OTHER 0      /* outside every timed part (also: the loop task not running) */
#define CYD_DT_UART 1       /* reading/answering the USB and Grove UARTs */
#define CYD_DT_MDNS 2       /* MDNS.begin */
#define CYD_DT_ACCEPT 3     /* the TCP server's accept */
#define CYD_DT_TCP_CHECK 4  /* WiFiClient::connected */
#define CYD_DT_TCP_READ 5   /* reading the TCP client (token, packets) */
#define CYD_DT_TCP_WRITE 6  /* sending on the TCP client */
#define CYD_DT_WIFI 7       /* WiFi status, start, stop, info */
#define CYD_DT_DRAW 8       /* drawing on the display */
#define CYD_DT_JPEG 9       /* a JPEG decoded on the loop's core */
#define CYD_DT_ZLIB 10      /* a ZRECT inflated */
#define CYD_DT_TOUCH 11
#define CYD_DT_SCAN 12
#define CYD_DT_MONITOR 13
#define CYD_DT_FLASH 14     /* NVS writes, firmware update writes */
#define CYD_DT_WAIT 15      /* waiting for the JPEG worker on the other core */

/* CYD -> host */
/* FRAME (unasked, never answered): u8 count, then per frame u32 timestamp us, u8 channel, i8 RSSI, u16 original length
 * (without the FCS), u16 captured length, the captured bytes (an 802.11 frame from its MAC header on, no FCS) */
#define CYD_FRAME 0x89
#define CYD_MON_STATS 0x8A  /* every second while monitoring, unasked: u8 channel, u32 seen, u32 sent, u32 dropped */
/* MON_DATA: u32 offset, u8 more (1: records left after these), then whole FRAME-format records (no count byte), as
 * many as fit in CYD_MAX_SEND (not CYD_MAX_REPLY: one full-snap record is 266 bytes) */
#define CYD_MON_DATA 0x8D
/* MON_INFO_R: u32 frames kept, u32 dropped, u32 ring_bytes (its size), u8 state (CYD_MON_NONE..DONE), u32 first_us (the
 * records' clock at the first frame heard, kept or dropped: the host anchors the capture's start there) */
#define CYD_MON_INFO_R 0x8E

#define CYD_WAKE_TOUCH 1    /* a touch wakes it (and it tells the host, which wakes the CardputerZero) */
#define CYD_WAKE_LINK 2     /* traffic on the Grove RX pin wakes it (IO27 only: an RTC pin) */

/* CYD -> host */
#define CYD_HELLO_ACK 0x81  /* u8 proto, u16 width, u16 height, u16 bar_y, u8 panel, firmware version text */
#define CYD_PONG 0x82
#define CYD_ACK 0x83
#define CYD_NAK 0x84        /* u8 reason (CYD_E_*) */
#define CYD_KEY 0x85        /* u8 key (CYD_K_*), u8 down; sent unasked, never answered */
#define CYD_WIFI_INFO 0x86  /* u8 state (CYD_WIFI_*), IPv4[4], i8 RSSI, u8 ssid_len, ssid, u8 name_len, mDNS host name */
/* sent unasked after a SCAN, never answered: u8 what, u8 index, u8 count (packets of this scan: 0..count-1), then per
 * network BSSID[6], i8 RSSI, u8 channel, u8 auth (ESP-IDF wifi_auth_mode_t), u8 ssid_len, ssid. No networks: one
 * packet with none. A failed scan (0.14.2): one packet with count 0. */
#define CYD_SCAN_RESULT 0x87
#define CYD_TOUCH 0x88      /* u16 x, u16 y (screen), u8 down (1 press/move, 0 release); unasked, never answered */

#define CYD_E_CRC 1
#define CYD_E_RANGE 2
#define CYD_E_LENGTH 3
#define CYD_E_TYPE 4
#define CYD_E_RLE 5         /* also: a zlib stream or JPEG that doesn't decode */

#define CYD_K_ESC 1
#define CYD_K_UP 2
#define CYD_K_DOWN 3
#define CYD_K_LEFT 4
#define CYD_K_RIGHT 5
#define CYD_K_ENTER 6
#define CYD_K_WAKE 7        /* a touch while the backlight is off: wakes the CardputerZero, presses nothing */

static inline uint16_t cyd_crc16(uint16_t crc, const uint8_t *p, size_t n) {
    while (n--) {
        crc ^= (uint16_t)(*p++) << 8;
        for (int i = 0; i < 8; i++)
            crc = (crc & 0x8000) ? (uint16_t)((crc << 1) ^ 0x1021) : (uint16_t)(crc << 1);
    }
    return crc;
}

static inline uint16_t cyd_u16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

/* Writes a whole packet to out (room for len + CYD_OVERHEAD) and returns its size. */
static inline size_t cyd_pack(uint8_t *out, uint8_t type, uint8_t seq, const uint8_t *payload, uint16_t len) {
    out[0] = CYD_SOF;
    out[1] = type;
    out[2] = seq;
    out[3] = (uint8_t)len;
    out[4] = (uint8_t)(len >> 8);
    for (uint16_t i = 0; i < len; i++)
        out[5 + i] = payload[i];
    uint16_t crc = cyd_crc16(0, out + 1, 4u + len);
    out[5 + len] = (uint8_t)crc;
    out[6 + len] = (uint8_t)(crc >> 8);
    return 7u + len;
}

enum { CYD_NONE = 0, CYD_PACKET = 1, CYD_BADCRC = -1, CYD_TOOLONG = -2 };

typedef struct {
    uint8_t state, type, seq;
    uint16_t len, got, crc;
    uint8_t *buf;
    uint16_t cap;
} cyd_parser;

static inline void cyd_parser_init(cyd_parser *p, uint8_t *buf, uint16_t cap) {
    p->state = 0;
    p->buf = buf;
    p->cap = cap;
}

/* Feeds one byte. CYD_PACKET: p->type, p->seq, p->buf[0..p->len) hold a packet. CYD_BADCRC: p->seq is the
 * damaged packet's (probably). Either way the parser is ready for the next packet. */
static inline int cyd_feed(cyd_parser *p, uint8_t b) {
    switch (p->state) {
    case 0:
        if (b == CYD_SOF)
            p->state = 1;
        return CYD_NONE;
    case 1:
        p->type = b;
        p->state = 2;
        return CYD_NONE;
    case 2:
        p->seq = b;
        p->state = 3;
        return CYD_NONE;
    case 3:
        p->len = b;
        p->state = 4;
        return CYD_NONE;
    case 4:
        p->len |= (uint16_t)(b << 8);
        if (p->len > p->cap) {
            p->state = 0;
            return CYD_TOOLONG;
        }
        p->got = 0;
        p->state = p->len ? 5 : 6;
        return CYD_NONE;
    case 5:
        p->buf[p->got++] = b;
        if (p->got == p->len)
            p->state = 6;
        return CYD_NONE;
    case 6:
        p->crc = b;
        p->state = 7;
        return CYD_NONE;
    case 7: {
        p->crc |= (uint16_t)(b << 8);
        p->state = 0;
        uint8_t h[4] = {p->type, p->seq, (uint8_t)p->len, (uint8_t)(p->len >> 8)};
        uint16_t c = cyd_crc16(cyd_crc16(0, h, 4), p->buf, p->len);
        return c == p->crc ? CYD_PACKET : CYD_BADCRC;
    }
    }
    p->state = 0;
    return CYD_NONE;
}

/* Decodes exactly npix pixels from n bytes of RLE; 0 if the stream is exactly that, -1 if not. */
static inline int cyd_rle_decode(const uint8_t *in, size_t n, uint16_t *out, size_t npix) {
    size_t i = 0, o = 0;
    while (o < npix) {
        if (i >= n)
            return -1;
        uint8_t h = in[i++];
        size_t cnt = (size_t)(h & 0x7F) + 1;
        if (o + cnt > npix)
            return -1;
        if (h & 0x80) {
            if (i + 2 > n)
                return -1;
            uint16_t c = cyd_u16(in + i);
            i += 2;
            while (cnt--)
                out[o++] = c;
        } else {
            if (i + 2 * cnt > n)
                return -1;
            while (cnt--) {
                out[o++] = cyd_u16(in + i);
                i += 2;
            }
        }
    }
    return i == n ? 0 : -1;
}

#endif
