# czlink protocol v1

The same byte stream runs over USB (vendor-class bulk OUT/IN pair) and over TCP
(port **5843**, mDNS `czscreen.local`, service `_czscreen._tcp`). Everything is
little-endian. The reference implementation is `apps/czscreen/proto/czlink.c`.

## Message header (12 bytes)

| Offset | Size | Field |
|---|---|---|
| 0 | 2 | magic `0x5A43` (bytes `C` `Z`) |
| 2 | 1 | type |
| 3 | 1 | flags (0) |
| 4 | 4 | payload length (max 1 MiB) |
| 8 | 4 | sequence number (sender-local, informational) |

After a bad magic, the receiver resyncs by scanning for the next `C Z`.

## Messages

| Type | Name | Direction | Payload |
|---|---|---|---|
| 0x01 | HELLO | both | u16 proto, u16 width, u16 height, u8 role (0 host, 1 board), u8 link (0 USB, 1 TCP), u32 caps, char fw[16] |
| 0x02 | PING | both | u32 token, u32 time_ms |
| 0x03 | PONG | both | echoes the PING payload |
| 0x10 | BLIT | host→board | u16 x, u16 y, u16 w, u16 h, u8 enc, u8 scale, u16 0, data |
| 0x11 | FRAME_END | host→board | u32 frame_id (board presents, then ACKs) |
| 0x12 | FRAME_ACK | board→host | u32 frame_id, u32 decode_us |
| 0x13 | FILL | host→board | u16 x, y, w, h, u16 rgb565 |
| 0x14 | SET_MODE | host→board | u8 rotation (0/90/180/270 ÷ 90) |
| 0x20 | TOUCH | board→host | u8 n, n × {u8 id, u8 state (0 up, 1 down, 2 move), u16 x, u16 y} |
| 0x30 | SET_BACKLIGHT | host→board | u8 percent, u16 fade_ms |
| 0x31 | SET_POWER | host→board | u8 mode: 0 active, 1 dim, 2 screen off, 3 light sleep (wake on touch/USB) |
| 0x32 | WIFI_CFG | host→board | u8 len + SSID, u8 len + password, u8 flags (bit0 warm standby, bit1 **access-point mode**: the board creates this network at `192.168.4.1`, WPA2, password 8+ chars) |
| 0x33 | STATUS | board→host | u16 batt_mv, u8 batt_pct (255 unknown), u8 link, u8 backlight, u8 power_mode, u8 wifi_state, i8 rssi, u32 uptime_s, u32 frames, u32 ipv4 |
| 0x34 | GET_STATUS | host→board | none |
| 0x40 | BENCH | host→board | any bytes, discarded (throughput test) |
| 0x50 | LOG | board→host | UTF-8 text |
| 0x60 | VIDEO_START | host→board | u16 width, u16 height, u8 fps, u8 flags (bit0 stream to host, bit1 preview on the panel), u32 kbps, u16 gop |
| 0x61 | VIDEO_STOP | host→board | none |
| 0x62 | VIDEO_DATA | board→host | u32 frame, u64 pts_us, u8 keyframe, 3 × 0, then **one H.264 access unit** (Annex-B) |
| 0x63 | VIDEO_INFO | board→host | u8 status (0 ok, 1 no camera, 2 bad mode, 3 error), u16 width, u16 height, u8 fps, char sensor[16]: the mode actually running |
| 0x64 | VIDEO_KEYFRAME | host→board | none (reserved: request an IDR) |

**caps bits:** 0 RLE, 1 JPEG (hardware decoder), 2 SCALE (2D accelerator), 3 TOUCH, 4 WIFI, 5 BATTERY, 6 CAMERA (a sensor was found at boot).

**BLIT encodings:** 0 = raw RGB565, 1 = RLE565, 2 = JPEG (baseline, any size).
`x,y` are destination pixels. `w,h` are source pixels. The rectangle covers
`w*scale × h*scale` on the screen.

**RLE565:** a control byte `c`. If `c & 0x80`, repeat the next pixel
`(c & 0x7F) + 1` times. Otherwise `c + 1` literal pixels follow.

## Flow

1. On connect, both sides send HELLO. The host learns the size and caps.
2. The host sends the BLITs for a frame, then FRAME_END. It keeps at most
   **2 frames** unacknowledged.
3. Either side sends PING every 500 ms. A link with no bytes received for
   **2 s** counts as dead.
4. After a (re)connect the host resends the whole screen.

## Failover

- **Board:** while USB is up, the C6 sits in reset (or warm standby if
  WIFI_CFG bit0). When USB goes quiet for 2 s or is unplugged, it starts Wi-Fi,
  listens on 5843 and announces mDNS. When USB comes back, it drops TCP.
- **Host (`--link auto`):** tries USB first, then TCP (`czscreen.local`, then `192.168.4.1` for the board's own access point). While on TCP it checks
  for USB every 2 s and moves back when it finds it. Over TCP it prefers JPEG
  for large rectangles. Over USB it uses JPEG only for areas RLE can't get under 1 byte/pixel
  (photo/video-like content), so UI stays lossless (`--jpeg auto|always|never`).

## Camera stream

VIDEO_DATA is not flow-controlled. When the link can't take a frame (Wi-Fi
backlog, USB busy for over 20 ms), the board **drops** it and resumes at the
next keyframe, so the stream stays live and decodable. The host starts writing
at the first keyframe. After a USB↔Wi-Fi failover the host sends VIDEO_START
again and the recording continues in the same file.
