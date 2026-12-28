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
#include <string.h>

#define CYD_PROTO_VERSION 1
#define CYD_SOF 0xC5
#define CYD_OVERHEAD 7           /* SOF, type, seq, len16 ... crc16 */
#define CYD_MAX_RECT_PIX (320 * 40)
#define CYD_MAX_PAYLOAD 26000    /* a 320x40 RECT of worst-case RLE is 25708 bytes */

/* host -> CYD */
#define CYD_HELLO 0x01      /* u32 baud to switch to after the reply, [u8 flags] -> HELLO_ACK */
#define CYD_HELLO_NO_BAR 1  /* HELLO flag (firmware 0.7): no touch-key bar, the picture area is the whole screen */
#define CYD_HELLO_NO_CRC 2  /* HELLO flag, only to a board with CYD_F_NO_CRC and only over its USB bulk interface: from
                              this HELLO on, that bulk session's packets (both ways) carry crc 0, unchecked (USB has its
                              own CRC). Ignored anywhere else: CRC checked as before */
#define CYD_PANEL_HAS_CAPS 4    /* HELLO_ACK panel byte, bit 2: this firmware answers CAPS (the ESP32-P4 board) */
/* CAPS_R board ids (the CYDs never send CAPS; listed so the host can name every board in one table) */
#define CYD_BOARD_CYD 0
#define CYD_BOARD_CYD2USB 1
#define CYD_BOARD_CYD2USB_ILI 2
#define CYD_BOARD_P4 16           /* GUITION JC4880P443: ESP32-P4, 800x480, ESP32-C6 radio */
/* CAPS_R feature bits */
#define CYD_F_ZLIB (1u << 0)
#define CYD_F_SLEEP (1u << 1)
#define CYD_F_OTA (1u << 2)
#define CYD_F_NO_BAR (1u << 3)
#define CYD_F_STRETCH (1u << 4)
#define CYD_F_ZOOM (1u << 5)
#define CYD_F_WIFI_LINK (1u << 6)
#define CYD_F_SCAN (1u << 7)
#define CYD_F_TOUCH_MODE (1u << 8)
#define CYD_F_MONITOR (1u << 9)
#define CYD_F_KEEP_OFF (1u << 10)
#define CYD_F_STORE (1u << 11)
#define CYD_F_DIAG (1u << 12)
#define CYD_F_PROFILES (1u << 13)
#define CYD_F_BAR (1u << 14)
#define CYD_F_JPEG_HW (1u << 15)    /* JPEG of any size, decoded in hardware (no 16-row band split needed) */
#define CYD_F_MULTITOUCH (1u << 16) /* TOUCH carries a finger id (later) */
#define CYD_F_BLE_SCAN (1u << 17)
#define CYD_F_AUDIO_OUT (1u << 18)
#define CYD_F_AUDIO_IN (1u << 19)
#define CYD_F_CAMERA (1u << 20)
#define CYD_F_IO (1u << 21)         /* GPIO panel */
#define CYD_F_MODBUS (1u << 22)     /* RS485 / Modbus RTU */
#define CYD_F_VIEW_FIT (1u << 23)   /* VIEW may carry the picture width; zoom fits it, centred (the P4 board) */
#define CYD_F_RAW (1u << 24)        /* RAWRECT (the P4 board, firmware 1.0.3) */
#define CYD_F_BULK (1u << 25)       /* cydproto also over a USB vendor bulk interface, 303a:82aa itf 2 (the P4 board, firmware 1.0.5) */
#define CYD_F_NO_CRC (1u << 26)     /* honours CYD_HELLO_NO_CRC on the bulk interface (the P4 board, firmware 1.0.9) */
#define CYD_F_RADIO (1u << 27)      /* RADIO / RADIO_GET: Wi-Fi and Bluetooth switches (the P4 board, firmware 1.1.0) */
#define CYD_F_VNC (1u << 28)        /* VNC_* (the P4 board, firmware 1.2.0) */
#define CYD_F_LOG (1u << 29)        /* LOG_FETCH: the board's own log over the link (the P4 board, firmware 1.1.7) */
#define CYD_F_SD (1u << 30)         /* SD_GET / SD_MODE: the board's microSD card (the P4 board, firmware 1.1.11) */
#define CYD_F_VNC_LISTEN (1u << 31) /* VNC_LISTEN / VNC_ALLOWED / VNC_APPROVE: Accept casts (the P4 board, firmware 1.2.0) */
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
#define CYD_CAPS 0x19       /* (no payload)                                     -> CAPS_R. Only asked when HELLO_ACK's panel byte
                               has CYD_PANEL_HAS_CAPS; a board that answers it is judged by its feature bits, not its version */
#define CYD_RAWRECT 0x1A    /* x, y, w, h (u16 each), w*h RGB565 LE pixels as they are -> ACK; NAK LENGTH unless exactly
                               8 + w*h*2 bytes. Only to a board with CYD_F_RAW, on high-speed USB (no zlib on the host) */
/* Radio switches (CYD_F_RADIO, the P4 board 1.1.0): saved on the board and applied; with both off its radio co-processor
 * (the ESP32-C6) is held in reset. Wi-Fi off also drops the Wi-Fi link. */
#define CYD_RADIO 0x1B      /* u8 wifi_on, u8 bt_on                             -> ACK */
#define CYD_RADIO_GET 0x1C  /*                                                  -> RADIO_INFO */
#define CYD_LOG_FETCH 0x23  /* u32 from (absolute log offset)                   -> LOG_DATA */
#define CYD_JP1_GET 0x29    /* empty -> JP1_INFO, when CYD_F_IO */
#define CYD_JP1_INFO 0x9A   /* repeated u8 contact, u8 GPIO, u8 level */
#define CYD_RADIO_INFO 0x91 /* u8 wifi_on, u8 bt_on, u8 c6_state (CYD_C6_*), the C6's esp_hosted version text ("" unknown) */
#define CYD_LOG_DATA 0x97   /* u32 start, u32 end (total written), the log bytes [start, start + n) */
/* microSD card (CYD_F_SD, the P4 board 1.1.11). SD_MODE: board (the board mounts the card), cp0 (it hands the card to the
 * host as a USB mass-storage drive on the same USB cable and does not touch it; its MSC interface reports "medium not
 * present" otherwise) or off (slot released, the card unpowered: safe to swap). The mode is saved on the board and
 * applied at boot (default board); a cp0 mode over the Wi-Fi link is NAKed (RANGE), as is an unknown mode. SD_GET answers
 * at once and re-probes the card (inserted or removed). A slot that failed to start (ERROR) is tried again by an SD_GET
 * (at most every 5 s, firmware 1.1.12) or by SD_MODE, also the same mode again. A change comes as SD_INFO unasked. Both NAK TYPE when the
 * board's SD support failed to start. */
#define CYD_SD_GET 0x24     /*                                                  -> SD_INFO */
#define CYD_SD_MODE 0x25    /* u8 mode (CYD_SD_MODE_*)                          -> ACK */
#define CYD_SD_MODE_BOARD 0
#define CYD_SD_MODE_CP0 1
#define CYD_SD_MODE_OFF 2
#define CYD_SD_INFO 0x98    /* u8 state (CYD_SD_*), u8 fs (CYD_FS_*), u64 size bytes, u64 free bytes (0 unless mounted),
                               a short error text (CYD_SD_ERROR) */
#define CYD_SD_NONE 0       /* no card */
#define CYD_SD_MOUNTED 1
#define CYD_SD_SHARED 2     /* the host's USB drive */
#define CYD_SD_ERROR 3      /* a card, not mounted (no FAT filesystem, or it failed): still shareable; or the slot failed */
#define CYD_SD_OFF 4        /* mode off */
#define CYD_FS_NONE 0       /* unknown or none */
#define CYD_FS_FAT12 1      /* FatFs's FS_* numbers */
#define CYD_FS_FAT16 2
#define CYD_FS_FAT32 3
#define CYD_FS_EXFAT 4
#define CYD_C6_OFF 0        /* both radios off: held in reset (no version), or on the P4 1.1.15+ once it has started
                             * this power-on, idle with Wi-Fi and BLE stopped (the version still sent) */
#define CYD_C6_STARTING 1
#define CYD_C6_READY 2
#define CYD_C6_FAILED 3
/* Bluetooth LE scan (CYD_F_BLE_SCAN, the P4 board 1.1.2): active, for 1-30 s (clamped). ACK at once, then when it ends
 * one BLE_RESULT per device (each MAC once: the strongest RSSI, the latest name; at most 200), then BLE_DONE. NAK RANGE
 * while Bluetooth is off or not up yet, or while a scan runs. Bluetooth off mid-scan ends it with what it found. */
#define CYD_BLE_SCAN 0x1D   /* u16 seconds                                      -> ACK */
#define CYD_BLE_RESULT 0x92 /* MAC[6] (as written: most significant byte first), u8 addr_type (0 public, 1 random), i8 RSSI,
                               u16 company id (manufacturer data; 0xFFFF none), u8 name_len, name (local name, <= 32 B) */
#define CYD_BLE_DONE 0x93   /* u16 count (the BLE_RESULTs sent) */
/* VNC viewer (CYD_F_VNC, the P4 board 1.2.0): the board shows a desktop over VNC (RFB 3.8) and owns the screen and touch
 * while a cast is busy (CONNECTING or ON): pictures, VIEW, BAR, STATUS and HELLO draw nothing meanwhile. */
#define CYD_VNC_START 0x1E  /* u8 host_len (0..63; 0 = the last source), host [A-Za-z0-9.-], u16 port, u8 pass_len (0..8),
                               pass, u8 flags (CYD_VNC_SAVE) -> ACK, then VNC_STATE. NAK LENGTH malformed; NAK RANGE
                               while busy, a bad host or port, or host_len 0 with no last source */
#define CYD_VNC_SAVE 1      /* store this password in NVS for this host:port; clear with a password: forget it */
#define CYD_VNC_STOP 0x1F   /* -> ACK (also when idle) */
#define CYD_VNC_SCAN 0x20   /* u16 ms (clamped 1000..10000) -> ACK, VNC_RESULTs, VNC_DONE; NAK RANGE unless joined, or one runs */
#define CYD_VNC_KEY 0x21    /* u32 X11 keysym, u8 down -> ACK; NAK RANGE unless a cast is on */
#define CYD_VNC_GET 0x22    /* -> VNC_STATE */
#define CYD_VNC_STATE 0x94  /* u8 state, u8 why, u16 w, u16 h, u16 port, u8 flags (bit0: a password is saved for this
                               source), u8 host_len, host, u8 name_len, name (<= 63), u8 reason_len, reason (<= 80, ASCII).
                               Unasked on every change (on the active link), and the reply to VNC_GET. Idle and failed
                               carry the last source (host, port, name) */
#define CYD_VNC_RESULT 0x95 /* u8 ipv4[4], u16 port, u8 name_len, name (<= 63), u8 host_len, host (<= 63, no ".local") */
#define CYD_VNC_DONE 0x96   /* u16 count (at most 32 results) */
#define CYD_VNC_IDLE 0
#define CYD_VNC_CONNECTING 1   /* also while reconnecting (why LOST) */
#define CYD_VNC_ON 2
#define CYD_VNC_FAILED 3
/* why */
#define CYD_VNC_W_NONE 0
#define CYD_VNC_W_WIFI_OFF 1     /* the Wi-Fi switch off, or the network kept off */
#define CYD_VNC_W_WIFI_UNSET 2
#define CYD_VNC_W_NOT_JOINED 3
#define CYD_VNC_W_CONNECT 4
#define CYD_VNC_W_AUTH 5
#define CYD_VNC_W_PASSWORD 6     /* the server wants a password and none was given or saved */
#define CYD_VNC_W_SECURITY 7
#define CYD_VNC_W_SIZE 8
#define CYD_VNC_W_PROTOCOL 9
#define CYD_VNC_W_LOST 10
#define CYD_VNC_W_STOPPED 11     /* VNC_STOP */
#define CYD_VNC_W_TOUCH 12       /* the top-left long press */
#define CYD_VNC_W_DENIED 13      /* an incoming cast denied on the board's prompt, or not answered in 20 s */
/* Accept casts (CYD_F_VNC_LISTEN): VNC's reverse connection. While VNC_LISTEN is on and the board's Wi-Fi is up it
 * listens on TCP 5500; a PC's or phone's VNC server connects to it. One connection at a time, at least 2 s apart; it
 * becomes a cast only once its first 12 bytes ("RFB 0...") have come, and its handshake up to the ServerInit must be done
 * 10 s after the accept (the prompt's wait apart); an address that failed or was denied is closed at once for 10 s. During a cast another connection is closed at once. A device not allowed yet gets an approve prompt on the board:
 * VNC_STATE ASKING (host: its address, name: its desktop name), 20 s, then denied; a device allowed "always" (address and
 * desktop name, up to 8 in NVS, the oldest dropped: a convenience, not a proof of identity) starts at once. A server that
 * asks for its VNC password (firmware 1.2.2) gets the one saved on the board for its address, else the prompt asks for it
 * first (ASKING with CYD_VNC_NEEDPASS, before the desktop name is known; 60 s): typed on cp0's keyboard (VNC_KEY: printable
 * characters, BackSpace, Enter allows this time, Escape denies) or sent with VNC_APPROVE; saved (address -> password, NVS,
 * forgotten with its device) only with SAVE and "always", once it worked; a saved one that fails is forgotten. That answer
 * is the approval: no second prompt. VNC_STATE's flags carry CYD_VNC_INCOMING while the last cast came in. */
#define CYD_VNC_LISTEN 0x26    /* u8 on -> ACK (off at boot: cydscreen sends its setting at every link and change) */
#define CYD_VNC_ALLOWED 0x27   /* u8 op (0 list, 1 forget one, 2 forget all) [, u8 index] -> VNC_ALLOWED_R; NAK RANGE bad op
                                  or index */
#define CYD_VNC_APPROVE 0x28   /* u8 answer (0 deny, 1 this time, 2 always) [, u8 flags (CYD_VNC_SAVE), u8 pass_len (0..8),
                                  pass (printable ASCII; for NEEDPASS: replaces what was typed when not empty)] -> ACK; NAK
                                  RANGE unless ASKING or a bad character, LENGTH malformed */
#define CYD_VNC_ALLOWED_R 0x99 /* u8 count, then per device (oldest first): u8 len, "address|desktop name" */
#define CYD_VNC_ASKING 4       /* VNC_STATE: the approve prompt shows */
#define CYD_VNC_INCOMING 2     /* VNC_STATE flags bit: the cast came in (Accept casts); host is the peer's address, port 0 */
#define CYD_VNC_LISTENING 4    /* VNC_STATE flags bit: the board listens now (VNC_STATE comes unasked when it changes) */
#define CYD_VNC_NEEDPASS 8     /* VNC_STATE flags bit: ASKING for the incoming cast's VNC password (firmware 1.2.2) */
#define CYD_VNC_LISTEN_PORT 5500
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
#define CYD_CAPS_R 0x90     /* u8 format (1), u8 board (CYD_BOARD_*), u32 max_payload (at most 65535: len is a u16), u32 max_rect_pix, u32 queue_bytes (what may
                               wait unacknowledged in its receive buffer), u8 touch_points, u8 bar_h (key bar height, 0 = none),
                               u32 features (CYD_F_*), char name[16]: 36 bytes */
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
#define CYD_WAKE_KEEP_WIFI 4   /* the P4 board (1.2.2): Wi-Fi and the Accept-casts listener stay up asleep; an incoming cast
                                  wakes it (and the host, as a touch does) */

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

/* Slicing-by-4 tables: cyd_crc_tab[k][b] is the CRC register after byte b followed by k zero bytes (2 KB, in flash).
 * Four bytes per table step instead of a dozen shifts and xors per byte: the P4 checks every byte of its USB bulk link. */
static const uint16_t cyd_crc_tab[4][256] = {
    {
        0x0000, 0x1021, 0x2042, 0x3063, 0x4084, 0x50A5, 0x60C6, 0x70E7, 0x8108, 0x9129, 0xA14A, 0xB16B,
        0xC18C, 0xD1AD, 0xE1CE, 0xF1EF, 0x1231, 0x0210, 0x3273, 0x2252, 0x52B5, 0x4294, 0x72F7, 0x62D6,
        0x9339, 0x8318, 0xB37B, 0xA35A, 0xD3BD, 0xC39C, 0xF3FF, 0xE3DE, 0x2462, 0x3443, 0x0420, 0x1401,
        0x64E6, 0x74C7, 0x44A4, 0x5485, 0xA56A, 0xB54B, 0x8528, 0x9509, 0xE5EE, 0xF5CF, 0xC5AC, 0xD58D,
        0x3653, 0x2672, 0x1611, 0x0630, 0x76D7, 0x66F6, 0x5695, 0x46B4, 0xB75B, 0xA77A, 0x9719, 0x8738,
        0xF7DF, 0xE7FE, 0xD79D, 0xC7BC, 0x48C4, 0x58E5, 0x6886, 0x78A7, 0x0840, 0x1861, 0x2802, 0x3823,
        0xC9CC, 0xD9ED, 0xE98E, 0xF9AF, 0x8948, 0x9969, 0xA90A, 0xB92B, 0x5AF5, 0x4AD4, 0x7AB7, 0x6A96,
        0x1A71, 0x0A50, 0x3A33, 0x2A12, 0xDBFD, 0xCBDC, 0xFBBF, 0xEB9E, 0x9B79, 0x8B58, 0xBB3B, 0xAB1A,
        0x6CA6, 0x7C87, 0x4CE4, 0x5CC5, 0x2C22, 0x3C03, 0x0C60, 0x1C41, 0xEDAE, 0xFD8F, 0xCDEC, 0xDDCD,
        0xAD2A, 0xBD0B, 0x8D68, 0x9D49, 0x7E97, 0x6EB6, 0x5ED5, 0x4EF4, 0x3E13, 0x2E32, 0x1E51, 0x0E70,
        0xFF9F, 0xEFBE, 0xDFDD, 0xCFFC, 0xBF1B, 0xAF3A, 0x9F59, 0x8F78, 0x9188, 0x81A9, 0xB1CA, 0xA1EB,
        0xD10C, 0xC12D, 0xF14E, 0xE16F, 0x1080, 0x00A1, 0x30C2, 0x20E3, 0x5004, 0x4025, 0x7046, 0x6067,
        0x83B9, 0x9398, 0xA3FB, 0xB3DA, 0xC33D, 0xD31C, 0xE37F, 0xF35E, 0x02B1, 0x1290, 0x22F3, 0x32D2,
        0x4235, 0x5214, 0x6277, 0x7256, 0xB5EA, 0xA5CB, 0x95A8, 0x8589, 0xF56E, 0xE54F, 0xD52C, 0xC50D,
        0x34E2, 0x24C3, 0x14A0, 0x0481, 0x7466, 0x6447, 0x5424, 0x4405, 0xA7DB, 0xB7FA, 0x8799, 0x97B8,
        0xE75F, 0xF77E, 0xC71D, 0xD73C, 0x26D3, 0x36F2, 0x0691, 0x16B0, 0x6657, 0x7676, 0x4615, 0x5634,
        0xD94C, 0xC96D, 0xF90E, 0xE92F, 0x99C8, 0x89E9, 0xB98A, 0xA9AB, 0x5844, 0x4865, 0x7806, 0x6827,
        0x18C0, 0x08E1, 0x3882, 0x28A3, 0xCB7D, 0xDB5C, 0xEB3F, 0xFB1E, 0x8BF9, 0x9BD8, 0xABBB, 0xBB9A,
        0x4A75, 0x5A54, 0x6A37, 0x7A16, 0x0AF1, 0x1AD0, 0x2AB3, 0x3A92, 0xFD2E, 0xED0F, 0xDD6C, 0xCD4D,
        0xBDAA, 0xAD8B, 0x9DE8, 0x8DC9, 0x7C26, 0x6C07, 0x5C64, 0x4C45, 0x3CA2, 0x2C83, 0x1CE0, 0x0CC1,
        0xEF1F, 0xFF3E, 0xCF5D, 0xDF7C, 0xAF9B, 0xBFBA, 0x8FD9, 0x9FF8, 0x6E17, 0x7E36, 0x4E55, 0x5E74,
        0x2E93, 0x3EB2, 0x0ED1, 0x1EF0,
    },
    {
        0x0000, 0x3331, 0x6662, 0x5553, 0xCCC4, 0xFFF5, 0xAAA6, 0x9997, 0x89A9, 0xBA98, 0xEFCB, 0xDCFA,
        0x456D, 0x765C, 0x230F, 0x103E, 0x0373, 0x3042, 0x6511, 0x5620, 0xCFB7, 0xFC86, 0xA9D5, 0x9AE4,
        0x8ADA, 0xB9EB, 0xECB8, 0xDF89, 0x461E, 0x752F, 0x207C, 0x134D, 0x06E6, 0x35D7, 0x6084, 0x53B5,
        0xCA22, 0xF913, 0xAC40, 0x9F71, 0x8F4F, 0xBC7E, 0xE92D, 0xDA1C, 0x438B, 0x70BA, 0x25E9, 0x16D8,
        0x0595, 0x36A4, 0x63F7, 0x50C6, 0xC951, 0xFA60, 0xAF33, 0x9C02, 0x8C3C, 0xBF0D, 0xEA5E, 0xD96F,
        0x40F8, 0x73C9, 0x269A, 0x15AB, 0x0DCC, 0x3EFD, 0x6BAE, 0x589F, 0xC108, 0xF239, 0xA76A, 0x945B,
        0x8465, 0xB754, 0xE207, 0xD136, 0x48A1, 0x7B90, 0x2EC3, 0x1DF2, 0x0EBF, 0x3D8E, 0x68DD, 0x5BEC,
        0xC27B, 0xF14A, 0xA419, 0x9728, 0x8716, 0xB427, 0xE174, 0xD245, 0x4BD2, 0x78E3, 0x2DB0, 0x1E81,
        0x0B2A, 0x381B, 0x6D48, 0x5E79, 0xC7EE, 0xF4DF, 0xA18C, 0x92BD, 0x8283, 0xB1B2, 0xE4E1, 0xD7D0,
        0x4E47, 0x7D76, 0x2825, 0x1B14, 0x0859, 0x3B68, 0x6E3B, 0x5D0A, 0xC49D, 0xF7AC, 0xA2FF, 0x91CE,
        0x81F0, 0xB2C1, 0xE792, 0xD4A3, 0x4D34, 0x7E05, 0x2B56, 0x1867, 0x1B98, 0x28A9, 0x7DFA, 0x4ECB,
        0xD75C, 0xE46D, 0xB13E, 0x820F, 0x9231, 0xA100, 0xF453, 0xC762, 0x5EF5, 0x6DC4, 0x3897, 0x0BA6,
        0x18EB, 0x2BDA, 0x7E89, 0x4DB8, 0xD42F, 0xE71E, 0xB24D, 0x817C, 0x9142, 0xA273, 0xF720, 0xC411,
        0x5D86, 0x6EB7, 0x3BE4, 0x08D5, 0x1D7E, 0x2E4F, 0x7B1C, 0x482D, 0xD1BA, 0xE28B, 0xB7D8, 0x84E9,
        0x94D7, 0xA7E6, 0xF2B5, 0xC184, 0x5813, 0x6B22, 0x3E71, 0x0D40, 0x1E0D, 0x2D3C, 0x786F, 0x4B5E,
        0xD2C9, 0xE1F8, 0xB4AB, 0x879A, 0x97A4, 0xA495, 0xF1C6, 0xC2F7, 0x5B60, 0x6851, 0x3D02, 0x0E33,
        0x1654, 0x2565, 0x7036, 0x4307, 0xDA90, 0xE9A1, 0xBCF2, 0x8FC3, 0x9FFD, 0xACCC, 0xF99F, 0xCAAE,
        0x5339, 0x6008, 0x355B, 0x066A, 0x1527, 0x2616, 0x7345, 0x4074, 0xD9E3, 0xEAD2, 0xBF81, 0x8CB0,
        0x9C8E, 0xAFBF, 0xFAEC, 0xC9DD, 0x504A, 0x637B, 0x3628, 0x0519, 0x10B2, 0x2383, 0x76D0, 0x45E1,
        0xDC76, 0xEF47, 0xBA14, 0x8925, 0x991B, 0xAA2A, 0xFF79, 0xCC48, 0x55DF, 0x66EE, 0x33BD, 0x008C,
        0x13C1, 0x20F0, 0x75A3, 0x4692, 0xDF05, 0xEC34, 0xB967, 0x8A56, 0x9A68, 0xA959, 0xFC0A, 0xCF3B,
        0x56AC, 0x659D, 0x30CE, 0x03FF,
    },
    {
        0x0000, 0x3730, 0x6E60, 0x5950, 0xDCC0, 0xEBF0, 0xB2A0, 0x8590, 0xA9A1, 0x9E91, 0xC7C1, 0xF0F1,
        0x7561, 0x4251, 0x1B01, 0x2C31, 0x4363, 0x7453, 0x2D03, 0x1A33, 0x9FA3, 0xA893, 0xF1C3, 0xC6F3,
        0xEAC2, 0xDDF2, 0x84A2, 0xB392, 0x3602, 0x0132, 0x5862, 0x6F52, 0x86C6, 0xB1F6, 0xE8A6, 0xDF96,
        0x5A06, 0x6D36, 0x3466, 0x0356, 0x2F67, 0x1857, 0x4107, 0x7637, 0xF3A7, 0xC497, 0x9DC7, 0xAAF7,
        0xC5A5, 0xF295, 0xABC5, 0x9CF5, 0x1965, 0x2E55, 0x7705, 0x4035, 0x6C04, 0x5B34, 0x0264, 0x3554,
        0xB0C4, 0x87F4, 0xDEA4, 0xE994, 0x1DAD, 0x2A9D, 0x73CD, 0x44FD, 0xC16D, 0xF65D, 0xAF0D, 0x983D,
        0xB40C, 0x833C, 0xDA6C, 0xED5C, 0x68CC, 0x5FFC, 0x06AC, 0x319C, 0x5ECE, 0x69FE, 0x30AE, 0x079E,
        0x820E, 0xB53E, 0xEC6E, 0xDB5E, 0xF76F, 0xC05F, 0x990F, 0xAE3F, 0x2BAF, 0x1C9F, 0x45CF, 0x72FF,
        0x9B6B, 0xAC5B, 0xF50B, 0xC23B, 0x47AB, 0x709B, 0x29CB, 0x1EFB, 0x32CA, 0x05FA, 0x5CAA, 0x6B9A,
        0xEE0A, 0xD93A, 0x806A, 0xB75A, 0xD808, 0xEF38, 0xB668, 0x8158, 0x04C8, 0x33F8, 0x6AA8, 0x5D98,
        0x71A9, 0x4699, 0x1FC9, 0x28F9, 0xAD69, 0x9A59, 0xC309, 0xF439, 0x3B5A, 0x0C6A, 0x553A, 0x620A,
        0xE79A, 0xD0AA, 0x89FA, 0xBECA, 0x92FB, 0xA5CB, 0xFC9B, 0xCBAB, 0x4E3B, 0x790B, 0x205B, 0x176B,
        0x7839, 0x4F09, 0x1659, 0x2169, 0xA4F9, 0x93C9, 0xCA99, 0xFDA9, 0xD198, 0xE6A8, 0xBFF8, 0x88C8,
        0x0D58, 0x3A68, 0x6338, 0x5408, 0xBD9C, 0x8AAC, 0xD3FC, 0xE4CC, 0x615C, 0x566C, 0x0F3C, 0x380C,
        0x143D, 0x230D, 0x7A5D, 0x4D6D, 0xC8FD, 0xFFCD, 0xA69D, 0x91AD, 0xFEFF, 0xC9CF, 0x909F, 0xA7AF,
        0x223F, 0x150F, 0x4C5F, 0x7B6F, 0x575E, 0x606E, 0x393E, 0x0E0E, 0x8B9E, 0xBCAE, 0xE5FE, 0xD2CE,
        0x26F7, 0x11C7, 0x4897, 0x7FA7, 0xFA37, 0xCD07, 0x9457, 0xA367, 0x8F56, 0xB866, 0xE136, 0xD606,
        0x5396, 0x64A6, 0x3DF6, 0x0AC6, 0x6594, 0x52A4, 0x0BF4, 0x3CC4, 0xB954, 0x8E64, 0xD734, 0xE004,
        0xCC35, 0xFB05, 0xA255, 0x9565, 0x10F5, 0x27C5, 0x7E95, 0x49A5, 0xA031, 0x9701, 0xCE51, 0xF961,
        0x7CF1, 0x4BC1, 0x1291, 0x25A1, 0x0990, 0x3EA0, 0x67F0, 0x50C0, 0xD550, 0xE260, 0xBB30, 0x8C00,
        0xE352, 0xD462, 0x8D32, 0xBA02, 0x3F92, 0x08A2, 0x51F2, 0x66C2, 0x4AF3, 0x7DC3, 0x2493, 0x13A3,
        0x9633, 0xA103, 0xF853, 0xCF63,
    },
    {
        0x0000, 0x76B4, 0xED68, 0x9BDC, 0xCAF1, 0xBC45, 0x2799, 0x512D, 0x85C3, 0xF377, 0x68AB, 0x1E1F,
        0x4F32, 0x3986, 0xA25A, 0xD4EE, 0x1BA7, 0x6D13, 0xF6CF, 0x807B, 0xD156, 0xA7E2, 0x3C3E, 0x4A8A,
        0x9E64, 0xE8D0, 0x730C, 0x05B8, 0x5495, 0x2221, 0xB9FD, 0xCF49, 0x374E, 0x41FA, 0xDA26, 0xAC92,
        0xFDBF, 0x8B0B, 0x10D7, 0x6663, 0xB28D, 0xC439, 0x5FE5, 0x2951, 0x787C, 0x0EC8, 0x9514, 0xE3A0,
        0x2CE9, 0x5A5D, 0xC181, 0xB735, 0xE618, 0x90AC, 0x0B70, 0x7DC4, 0xA92A, 0xDF9E, 0x4442, 0x32F6,
        0x63DB, 0x156F, 0x8EB3, 0xF807, 0x6E9C, 0x1828, 0x83F4, 0xF540, 0xA46D, 0xD2D9, 0x4905, 0x3FB1,
        0xEB5F, 0x9DEB, 0x0637, 0x7083, 0x21AE, 0x571A, 0xCCC6, 0xBA72, 0x753B, 0x038F, 0x9853, 0xEEE7,
        0xBFCA, 0xC97E, 0x52A2, 0x2416, 0xF0F8, 0x864C, 0x1D90, 0x6B24, 0x3A09, 0x4CBD, 0xD761, 0xA1D5,
        0x59D2, 0x2F66, 0xB4BA, 0xC20E, 0x9323, 0xE597, 0x7E4B, 0x08FF, 0xDC11, 0xAAA5, 0x3179, 0x47CD,
        0x16E0, 0x6054, 0xFB88, 0x8D3C, 0x4275, 0x34C1, 0xAF1D, 0xD9A9, 0x8884, 0xFE30, 0x65EC, 0x1358,
        0xC7B6, 0xB102, 0x2ADE, 0x5C6A, 0x0D47, 0x7BF3, 0xE02F, 0x969B, 0xDD38, 0xAB8C, 0x3050, 0x46E4,
        0x17C9, 0x617D, 0xFAA1, 0x8C15, 0x58FB, 0x2E4F, 0xB593, 0xC327, 0x920A, 0xE4BE, 0x7F62, 0x09D6,
        0xC69F, 0xB02B, 0x2BF7, 0x5D43, 0x0C6E, 0x7ADA, 0xE106, 0x97B2, 0x435C, 0x35E8, 0xAE34, 0xD880,
        0x89AD, 0xFF19, 0x64C5, 0x1271, 0xEA76, 0x9CC2, 0x071E, 0x71AA, 0x2087, 0x5633, 0xCDEF, 0xBB5B,
        0x6FB5, 0x1901, 0x82DD, 0xF469, 0xA544, 0xD3F0, 0x482C, 0x3E98, 0xF1D1, 0x8765, 0x1CB9, 0x6A0D,
        0x3B20, 0x4D94, 0xD648, 0xA0FC, 0x7412, 0x02A6, 0x997A, 0xEFCE, 0xBEE3, 0xC857, 0x538B, 0x253F,
        0xB3A4, 0xC510, 0x5ECC, 0x2878, 0x7955, 0x0FE1, 0x943D, 0xE289, 0x3667, 0x40D3, 0xDB0F, 0xADBB,
        0xFC96, 0x8A22, 0x11FE, 0x674A, 0xA803, 0xDEB7, 0x456B, 0x33DF, 0x62F2, 0x1446, 0x8F9A, 0xF92E,
        0x2DC0, 0x5B74, 0xC0A8, 0xB61C, 0xE731, 0x9185, 0x0A59, 0x7CED, 0x84EA, 0xF25E, 0x6982, 0x1F36,
        0x4E1B, 0x38AF, 0xA373, 0xD5C7, 0x0129, 0x779D, 0xEC41, 0x9AF5, 0xCBD8, 0xBD6C, 0x26B0, 0x5004,
        0x9F4D, 0xE9F9, 0x7225, 0x0491, 0x55BC, 0x2308, 0xB8D4, 0xCE60, 0x1A8E, 0x6C3A, 0xF7E6, 0x8152,
        0xD07F, 0xA6CB, 0x3D17, 0x4BA3,
    },
};

static inline uint16_t cyd_crc16(uint16_t crc, const uint8_t *p, size_t n) {
    for (; n >= 4; n -= 4, p += 4)   /* four bytes per step, the same CRC as bit by bit */
        crc = (uint16_t)(cyd_crc_tab[3][(crc >> 8) ^ p[0]] ^ cyd_crc_tab[2][(crc & 0xFF) ^ p[1]] ^ cyd_crc_tab[1][p[2]] ^
                         cyd_crc_tab[0][p[3]]);
    while (n--)
        crc = (uint16_t)((crc << 8) ^ cyd_crc_tab[0][(crc >> 8) ^ *p++]);
    return crc;
}

static inline uint16_t cyd_u16(const uint8_t *p) { return (uint16_t)(p[0] | (p[1] << 8)); }

/* Writes a whole packet to out (room for len + CYD_OVERHEAD) and returns its size; crc 0 instead when !crc. */
static inline size_t cyd_pack_crc(uint8_t *out, uint8_t type, uint8_t seq, const uint8_t *payload, uint16_t len, int crc) {
    out[0] = CYD_SOF;
    out[1] = type;
    out[2] = seq;
    out[3] = (uint8_t)len;
    out[4] = (uint8_t)(len >> 8);
    for (uint16_t i = 0; i < len; i++)
        out[5 + i] = payload[i];
    uint16_t c = crc ? cyd_crc16(0, out + 1, 4u + len) : 0;
    out[5 + len] = (uint8_t)c;
    out[6 + len] = (uint8_t)(c >> 8);
    return 7u + len;
}

static inline size_t cyd_pack(uint8_t *out, uint8_t type, uint8_t seq, const uint8_t *payload, uint16_t len) {
    return cyd_pack_crc(out, type, seq, payload, len, 1);
}

enum { CYD_NONE = 0, CYD_PACKET = 1, CYD_BADCRC = -1, CYD_TOOLONG = -2 };

typedef struct {
    uint8_t state, type, seq;
    uint16_t len, got, crc;
    uint8_t *buf;
    uint16_t cap;
    uint8_t nocrc;   /* 1: the crc field is not checked (a CYD_HELLO_NO_CRC bulk session); cyd_parser_init clears it */
} cyd_parser;

static inline void cyd_parser_init(cyd_parser *p, uint8_t *buf, uint16_t cap) {
    p->state = 0;
    p->buf = buf;
    p->cap = cap;
    p->nocrc = 0;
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
        if (p->nocrc)
            return CYD_PACKET;
        uint8_t h[4] = {p->type, p->seq, (uint8_t)p->len, (uint8_t)(p->len >> 8)};
        uint16_t c = cyd_crc16(cyd_crc16(0, h, 4), p->buf, p->len);
        return c == p->crc ? CYD_PACKET : CYD_BADCRC;
    }
    }
    p->state = 0;
    return CYD_NONE;
}

/* Feeds up to n bytes, stopping after one that ends a packet (or fails one): returns how many it took, *r the result
 * as cyd_feed's. A payload goes into p->buf with one memcpy per call instead of a call per byte. */
static inline size_t cyd_feed_buf(cyd_parser *p, const uint8_t *d, size_t n, int *r) {
    size_t i = 0;
    *r = CYD_NONE;
    while (i < n && *r == CYD_NONE) {
        if (p->state == 5) {
            size_t k = (size_t)(p->len - p->got);
            if (k > n - i)
                k = n - i;
            memcpy(p->buf + p->got, d + i, k);
            p->got = (uint16_t)(p->got + k);
            i += k;
            if (p->got == p->len)
                p->state = 6;
        } else
            *r = cyd_feed(p, d[i++]);
    }
    return i;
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
