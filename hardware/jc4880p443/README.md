# GUITION JC4880P443C_I_W (ESP32-P4 4.3" touch board)

> **Using it as the CardputerZero's second screen?** Start with the **[user guide](docs/GUIDE.md)**: connecting,
> first start, the big-screen interface, Cast, settings and troubleshooting. This page is the hardware notes.

**More:** [I/O reference](io-reference.html) · [pinout](pinout.svg) · [protocol](PROTOCOL.md) · [firmware/](firmware/) · [3D model](mech/) · cydscreen: [apps/cydscreen](../../apps/cydscreen/)

A 4.3" 480x800 IPS board (ST7701S over MIPI-DSI, GT911 touch) built on an
ESP32-P4 (RISC-V, 2 cores, 360 MHz, 32 MB PSRAM, 16 MB flash). An ESP32-C6
provides Wi-Fi 6 and BLE. `_Y` suffix = the version with a case.

> **Source warning:** the pins below come from one community source, the
> `esp32p4-jc4880p443` skill by alexex1993 (github.com/alexex1993/mcu-skills).
> It says the pins were checked against Guition's `JP4880P443_V1.0.pdf` netlist
> on a rev v1.3 board. We have not checked them ourselves. Before wiring
> anything, check them against the Guition schematic, and confirm with a meter
> any pin marked (?).

## Pinout

![JC4880P443 pinout](pinout.svg)

Community notes with schematic sheets: [ultramcu/guition-jc4880p443c-i-w](https://github.com/ultramcu/guition-jc4880p443c-i-w). Cases and stands (no board model yet): search JC4880P443 on [MakerWorld](https://makerworld.com/en/search/models?keyword=JC4880P443).

| Function | Pins |
|---|---|
| LCD (MIPI-DSI 2-lane, 750 Mbps, RGB565) | RST **GPIO5**; DSI PHY powered by on-chip LDO ch3 @ 2.5 V |
| Backlight (MP3202 boost EN, PWM via LEDC) | **GPIO23** (10K pull-down: dark until driven) |
| I2C (shared, ~1.5K pull-ups) | SDA **GPIO7**, SCL **GPIO8** |
| Touch GT911 | addr **0x5D** (also answers on 0x14), INT **GPIO21**, RST **GPIO22** (the Guition BSP wrongly lists these as NC) |
| Audio codec ES8311 | I2C 0x18. I2S: MCLK **13**, BCLK **12**, LRCK **10**, DOUT **9** (to codec), DIN **48** (mic) |
| Speaker amp enable | **GPIO11**, active high, speaker on CN1 |
| microSD (SDMMC slot 0, 4-bit) | CLK **43**, CMD **44**, D0-D3 **39/40/41/42**; card power from LDO ch4 (mount fails 0x107 without it) |
| ESP32-C6 (SDIO slot 1, esp_hosted) | CLK **18**, CMD **19**, D0-D3 **14/15/16/17**, C6 reset **GPIO54** (active high) |
| USB-C (full speed) | P4 USB-Serial/JTAG (303A:1001), GPIO24/25: flashing and console |
| USB-C (high speed) | USB OTG (host/device), no console |
| UART0 (CN2) | GPIO37 TX (CN2-2) / GPIO38 RX (CN2-3), see [data cable](DOCK.md#cn2-data-cable) |
| UART1 (J5) and RS485 (J4, MAX485) | GPIO26 / GPIO27. RS485 is powered only from USB/VIN, so it doesn't work on battery |
| Battery (IP5306 charger, CN4) | sense **GPIO53** (ADC2_CH4), divider x1.68; reads ~4.2 V even with no cell fitted |
| Buttons | BOOT **GPIO35** (active low, strap), SW2 reset, SW3 power |
| Camera | SCCB at 0x36 on the shared I2C bus |

**Free GPIO on JP1 (2x13):** 28, 29, 30, 31, 32, 33, 34, 49, 50, 51, 52.
Ignore the RMII labels on the silkscreen: they were copied from a sister board,
and this board has no Ethernet.

**Don't reuse:** 5, 6, 14-19, 54 (C6 link), 7/8, 9-13, 48, 23, 24/25, 53.

**Build gotcha:** a rev v1.x P4 needs `CONFIG_ESP32P4_SELECTS_REV_LESS_V3=y`
and `CONFIG_ESP32P4_REV_MIN_100=y`. Without them it crashes at boot with
"Illegal instruction". The registry ST7701 driver needs Guition's custom init
table, or the screen stays black.

## Wiring it to the CardputerZero

### USB (main link)

The CardputerZero's CM0 has **one** USB 2.0 High Speed controller. In **host
mode** it feeds a GL852G 4-port hub, so every port below shares the same
480 Mbit/s:

| Hub port | CardputerZero connector | Use for CZScreen |
|---|---|---|
| 1 | Built-in Ethernet (SR9900A) | Shares bandwidth while in use (at most ~12 MB/s at 100 Mbit) |
| 2 | **USB-A** | **Option 1:** USB-A to USB-C **data** cable to the board's **high-speed** USB-C |
| 3 | **Left USB-C** | **Option 2:** USB-C to USB-C, same speed |
| 4 | EXT/Cap pins 1/3 (`HAT_SW` high) | **Option 3:** a Cap that brings USB (and 5 V) to the board: the neatest permanent dock |

- The CardputerZero must be in **host mode**. In device mode (the ADB setup), the hub and all of these ports are off.
- On the board, use the **high-speed** USB-C. The other USB-C (full speed, USB-Serial/JTAG) is only for flashing and the log console.
- The board enumerates as `303a:82aa`. Install `apps/czscreen/packaging/60-czscreen.rules` so czscreen can claim it without root.

### Power

The board draws about **1.6 W** at normal brightness (5 V, ~320 mA), mostly the
backlight. Everything on the CardputerZero's USB, Grove and EXT shares **under
3 W** on average (`docs/HARDWARE.md`). Pick one:

1. **Leave CN4 empty** and use a protected 5 V power bank with Wi-Fi for independent operation. See [Battery](docs/GUIDE.md#battery).
2. **Dim the backlight** (`czscreen --backlight 40`). Auto-dim after 60 s is built in.
3. **Power the board separately**, for example a Cap with its own 5 V input feeding the board and the CardputerZero.

Without one of these, expect brownouts at full brightness, especially with Ethernet or other USB devices in use.

### Speeds (estimates until `czscreen --bench` runs on the real hardware)

| Bottleneck | Throughput |
|---|---|
| CardputerZero USB controller (DWC2, as on the Pi Zero 2) | **~20–30 MB/s** bulk, and it costs CPU (interrupt-heavy) |
| P4 USB HS device (TinyUSB) | ~25–40 MB/s, not the limit |
| **USB end to end** | **~20–30 MB/s** |
| C6 Wi-Fi through esp_hosted SDIO | ~36 Mbit/s UDP measured on the same P4+C6 setup; TCP **~2–4 MB/s** |

| Use | Raw size/frame | Over USB | Over Wi-Fi |
|---|---|---|---|
| Mirror the CardputerZero (320x170, x2 on the board) | 109 KB | **60 fps** (panel-limited), usually a few KB/frame after diff + RLE | 30+ fps with JPEG |
| Native 800x480 second screen: UI | 768 KB | 50–60 fps with diff + RLE | 20–30 fps |
| Native 800x480: raw full frame over USB bulk, no CRC (firmware 1.0.11, cydscreen 0.25.2) | 768 KB | **27.8-28.7 fps** (21 MB/s); the board log shows 0% waiting for its lock and the receive ring never full; earlier steps: 1.0.7 16.2 fps, 1.0.9 23.3 fps | n/a (raw is USB only) |
| Native 800x480: raw full frame over USB bulk (firmware 1.0.5, cydscreen 0.25.0) | 768 KB | **10.0 fps** (7.5 MB/s); a 200x150 tile 20.6 fps; the bulk link itself carries 43.7 MB/s (4 transfers in flight), so cp0 (52 ms per full frame) and the board's per-packet work are now the limit | n/a (raw is USB only) |
| Native 800x480: big-screen UI, raw full frame (firmware 1.0.4, USB high speed) | 768 KB | **6.9 fps** (5.2 MB/s; 1.0.3 was 2.9 fps); zlib 1.0 fps (random-pixel worst case); the bare CDC link does 9.7 MB/s, about 12 fps for full raw frames; cp0 spends 52 ms per frame | n/a (raw is USB only) |
| Native 800x480: big-screen UI, tile updates (changed tiles only) | a few KB | **16.5 fps** in the bench tile test; cp0 spends 9.6 ms per 200x150 tile | n/a |
| Native 800x480: video | 768 KB | ~25–35 fps raw; **30+ fps with JPEG** (`--jpeg auto` switches to it for video-like areas) | ~15–25 fps with JPEG |

Board-side limits: the panel refreshes at about **50 Hz** with the guessed
timings; the PPA (the P4's 2D engine) rotates and scales the picture onto it
(firmware 1.0.2), once per frame (1.0.6).

### Wi-Fi

The ESP32-C6 provides Wi-Fi 6 (**2.4 GHz only**). Three ways to connect:

| Setup | How | Good | Bad |
|---|---|---|---|
| **Both on a router** | `czscreen --wifi 'SSID:pass'` (sent over USB once, stored on the board) | The CardputerZero keeps internet over Wi-Fi | Every frame crosses the air twice (CZ→AP→board), which halves throughput. Needs a router |
| **Board is the access point** | `czscreen --wifi-ap 'CZScreen:password'`, then join `CZScreen` from the CardputerZero (`nmcli dev wifi connect CZScreen password ...`). The board is at `192.168.4.1`, which czscreen finds without mDNS | Direct link, full speed, no router | The CardputerZero's only Wi-Fi radio is busy with the board (use Ethernet for internet) |
| **CardputerZero is the access point** | `nmcli dev wifi hotspot ...` on the CardputerZero, then `czscreen --wifi 'HotspotSSID:pass'` | Direct link, and other devices can join too | The CardputerZero loses its upstream Wi-Fi. Hotspot setup is on the CardputerZero side |

Wi-Fi comes up on its own when USB has been quiet for 2 s, if credentials are
stored. `--warm` keeps it running while on USB, so failover is about 1 s
instead of about 3–5 s, at the cost of more power.

## What to offload to the board

The CardputerZero (4x A53 @ 1 GHz, 512 MB, Linux) is **much faster** at general
computing than the P4 (2x RISC-V @ 360 MHz, 32 MB). So the board takes the jobs
its **dedicated hardware** or **real-time behaviour** is good at, not general
computing:

| Offload | P4 hardware | Status |
|---|---|---|
| Display: decode, scale, rotate, compose, touch | JPEG decoder, PPA 2D accelerator, MIPI-DSI, GT911 | **Built** (PPA is a TODO) |
| Camera capture and recording/streaming | MIPI-CSI input, ISP, **H.264 encoder (1080p30)**, JPEG encoder | Idea: the CZ gets a finished H.264 stream for almost no CPU |
| Radio monitoring | ESP32-C6: Wi-Fi monitor, BLE scan, 802.15.4 | Planned (see Monitor mode below) |
| Real-time / field I/O | RS485 (MAX485), UARTs, 11 free GPIO, precise timers, LP core | Idea: Modbus/serial sniffing, logic analyser, pulse timing |
| Audio | ES8311 codec, mic, speaker amp | Idea: intercom or sound for the CZ |
| Storage | microSD, 4-bit SDMMC | Idea: capture to the board's SD card |

## Linux on the ESP32-P4: plan

The P4 is RV32IMAFC with **no MMU**, so standard Linux will not run.
Realistic routes, easiest first:

1. **Emulated RV32 Linux** (mini-rv32ima-style emulator running as an
   ESP-IDF app). The emulator loads a tiny Buildroot kernel and initramfs into
   PSRAM. It's slow, but it has been done on much weaker ESP32s, and the P4's
   32 MB PSRAM is plenty. Console over USB-Serial/JTAG first, then add a
   framebuffer console on the LCD.
2. **Native no-MMU Linux** (`CONFIG_MMU=n`, flat or FDPIC binaries, Buildroot
   + uClibc/busybox). Real work: the board needs a device tree, a P4 interrupt
   controller and timer driver, a UART driver, and a bootloader stage that
   loads the kernel into PSRAM. Expect weeks. Upstream RISC-V no-MMU support is
   mainly RV64 (K210), so RV32 no-MMU may need patches. Check current status
   before committing to this route.
3. Drivers after boot: SD (SDMMC), then the display (DSI), then touch
   (GT911), then Wi-Fi (esp_hosted over SDIO, the hardest).

Milestone 1: a busybox shell over USB serial (route 1).

## Camera offload (H.264 at up to 720p60)

The CardputerZero's own IMX219 camera already has hardware H.264 (the CM0's
VideoCore, used by jbweb). This adds a **second camera on the board**. The P4
captures it (MIPI-CSI → ISP), encodes H.264 in hardware (rated 1080p30, which
is the same pixel rate as 720p60) and streams it. It can also show a live
preview on its own panel through the PPA, with no round trip. The
CardputerZero only stores or serves the bytes.

```
sensor ─CSI─▶ ISP ─YUV420─▶ H.264 encoder (zero copy) ─▶ USB / Wi-Fi ─▶ czscreen --camera ─▶ file / ffmpeg / jbweb
                       └──▶ PPA scale + rotate ─▶ panel framebuffer (live preview)
```

**Which camera to get.** We don't know this board's connector pinout yet. The
P4 reference board (which Guition copied) uses a 2-lane MIPI-CSI FPC. Buy a
module made for the ESP32-P4 Function EV Board, or for the board's own vendor
kit if Guition sells one.

| Sensor | Fastest mode with the stock driver | Notes |
|---|---|---|
| **SC2336** (2 MP) | **1280x720 @ 60 fps** (RAW10) | **Recommended.** Espressif's P4 EV-board camera; the firmware defaults to this mode |
| OV5647 (Pi camera v1, 5 MP) | 800x640 @ 50 fps, 1080p30 | The I2C scan address 0x36 in our pinout notes matches it, so this may be the intended module. No 60 fps mode in the driver |
| SC132GS (global shutter, mono) | 1080x1280 @ 60 | For machine vision |
| SC035HGS / OV9281 (global shutter) | 640x480 @ 100–120 | High-speed capture |

Both SC2336 and OV5647 are auto-detected at boot (`CAMERA` cap bit). The
sensor runs its configured default mode, and VIDEO_INFO reports the real
size and fps. Choosing the closest mode to the request is a TODO.

**60 fps checklist:** the SC2336 720p60 mode is on, the panel retimed to 60 Hz
(34 MHz DPI clock, check at bring-up), the encoder fed zero-copy, the preview
through the PPA (no CPU per pixel), and the camera task on core 1, away from
USB/Wi-Fi receive. Bitrate: 6 Mbit/s at 720p60 is about 0.75 MB/s, a few % of
USB and within Wi-Fi.

## Monitor mode / sniffing on the ESP32-C6

Checked against esp_hosted 2.13.1 and esp_wifi_remote 0.14.5 (the versions the firmware uses).

| Capability | C6 silicon | Through the stock esp_hosted link | Route |
|---|---|---|---|
| Wi-Fi promiscuous RX (management, data and control frames, RSSI, channel, rate) | Yes, **2.4 GHz only** (the C6 has no 5 GHz) | **No**: `esp_wifi_set_promiscuous*` are stubs that return `ESP_ERR_NOT_SUPPORTED`. The protobuf messages exist, but no RPC is wired up | Custom C6 firmware (below) |
| Raw 802.11 TX (`esp_wifi_80211_tx`) | Limited: ESP-IDF blocks some frame types (for example deauth) | No | Custom C6 firmware |
| Channel hopping | Yes (`esp_wifi_set_channel` while promiscuous) | No | Custom C6 firmware |
| BLE scanning (all advertisements, passive or active) | Yes, BLE 5 | **Yes**: Hosted HCI with NimBLE/Bluedroid on the P4 | Works with stock esp_hosted |
| BLE connection sniffing (following a connection's hops) | Not through Espressif's closed controller | No | Not practical |
| Bluetooth Classic | **No**: the C6 is BLE-only | n/a | n/a |
| 802.15.4 (Zigbee/Thread) sniffing | Yes (`esp_ieee802154` promiscuous) | No | Custom C6 firmware |

**Not Linux monitor mode.** There's no radiotap and no `iw`. The C6 hands over
frames with an `rx_ctrl` header (RSSI, rate, channel, noise floor). We can wrap
these as pcap (LINKTYPE_IEEE802_11 or radiotap) for Wireshark.

### Prior work to build on

| Project | What it proves | Notes |
|---|---|---|
| [r4d10n/esp32p4-c6-wifi-test](https://github.com/r4d10n/esp32p4-c6-wifi-test) | **Promiscuous RX and raw 802.11 TX on a P4 + C6 over esp_hosted SDIO**, the same setup as this board (Waveshare P4-WIFI6-NANO, also C6 reset on GPIO54) | Uses esp_hosted **CustomRpc** (ID 388, since v2.8.1; our 2.13.1 has it). A small extension on the C6 calls `esp_wifi_set_promiscuous`, `esp_wifi_set_channel`, the filter, and `esp_wifi_80211_tx`. Frames come back as CustomRpc events (up to 4000 B each). The C6 is reflashed **from the P4 through esp_hosted OTA**, so no wiring is needed. Needs `CONFIG_ESP_HOSTED_ENABLE_PEER_DATA_TRANSFER=y` and `CONFIG_ESP_HOSTED_MAX_CUSTOM_MSG_HANDLERS=8` on both sides. Measured: 514 frames in 10 s (mgmt + data), about 85 µs of CPU per frame, raw TX up to about 2000 frames/s, Wi-Fi about 36 Mbit/s at 40 MHz SDIO. Channel-locked while connected as a station. TX allows beacon, probe, action and non-QoS data frames. **No licence is stated**, so we write our own, not copy |
| [Thenewmanator15/esp32c6-sniffer](https://github.com/Thenewmanator15/esp32c6-sniffer) (MIT) | A complete **Wi-Fi / BLE / 802.15.4 sniffer on a bare C6** with a Wireshark extcap over USB | Only one radio at a time, because they share the 2.4 GHz front end. Wi-Fi goes out as radiotap (DLT 127), 802.15.4 as TAP (DLT 283), BLE as HCI H4 (DLT 201). Output is pcapng. **BLE captures advertisements only, not connections.** Channel-hop dwell needs about 300 ms or more, or beacons are lost. Documents a "deaf Wi-Fi receiver" bug and its fix (cleanly start and then stop 802.15.4 at boot). Needs ESP-IDF 6.1+, and Wi-Fi heard nothing on 6.0.2 |
| [PaulFreck/Sniffer-Esp32](https://github.com/PaulFreck/Sniffer-Esp32) | Espressif-style sniffer example (C6 supported) that writes pcap to SD | Same pattern as the old ESP-IDF `simple_sniffer` example |
| [Grrtzm/ESP32C6_Wireshark_802.15.4_Sniffer](https://github.com/Grrtzm/ESP32C6_Wireshark_802.15.4_Sniffer) | 802.15.4 sniffer with Wireshark TAP output (RSSI, LQI, channel) | Zigbee/Thread only |
| [ESP-IDF Wi-Fi guide (C6), sniffer mode](https://docs.espressif.com/projects/esp-idf/en/v5.2/esp32c6/api-guides/wifi.html) | The official API: `esp_wifi_set_promiscuous*`, filters, `rx_ctrl` metadata | |

**Planned route: custom C6 "sniffer" firmware.**
1. Two ways to flash the C6:
   - **JP1** carries the C6's UART0, the IO9 boot strap and EN, so a USB-UART adapter can flash it.
   - esp_hosted can also update the C6 from the P4 (slave OTA), so no extra wiring.
2. Two options for the firmware:
   - **(a) Preferred, proven by r4d10n:** extend the esp_hosted slave through CustomRpc. This keeps normal Wi-Fi and the czscreen fallback, and the C6 is updated by OTA from the P4.
   - **(b)** A dedicated sniffer image (like esp32c6-sniffer) for the BLE and 802.15.4 captures that esp_hosted can't do. No normal Wi-Fi while it runs.
3. The P4 forwards frames to the CardputerZero over USB as a new czlink message
   (`CZL_PCAP`). czscreen writes them to pcapng with the same link types as
   esp32c6-sniffer (127 / 283 / 201), or pipes them to Wireshark. Bandwidth is
   not a concern: a busy channel is well under 1 MB/s, and USB carries 20+ MB/s.

Only capture networks you own or are authorised to test.
