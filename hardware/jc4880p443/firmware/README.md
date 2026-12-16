# cydscreen firmware for the ESP32-P4 board (GUITION JC4880P443)

The board is a **cydscreen device**: the CardputerZero's cydscreen service drives it exactly as it drives a CYD
(protocol: `apps/cydscreen/firmware/src/cydproto.h`, shared), and its CAPS reply says what more it can do. ESP-IDF
**5.5** project. The source version is `CYD_FW_VERSION` in `main/cyd.h`.

## P4 firmware status

| CYD firmware | Status | Application SHA-256 |
| --- | --- | --- |
| 1.3.3 CN2 | Last hardware-tested version. Included in the 0.33.1 arm64 package build. | `19eecb7ec9b3d9ee0c294093b96b1b994c91f567e92fb4ef41828a822008c2c0` |
| 1.3.4 CN2 | Experimental source and application build. USB transfer stalled before commit. Higher UART speeds remain unverified. | `e587c3eb6f9c70843ea06e7943f97f11efd831b1372ae04795dadac4a88bc34c` |

The checksums identify these particular ESP-IDF 5.5.4 application builds for P4 v3.1 and later.
See [the bench results](../DOCK.md#cn2-data-cable) for tested links and limits.
An application-only `firmware.bin` belongs in an app slot. Never write it at address zero.
The existing [microSD passthrough](../docs/GUIDE.md#microsd-card) works on 1.3.3.

## Ports

| Board port | Use |
|---|---|
| **High-speed USB-C** | **To the CardputerZero's USB-A** (A-to-C data cable). CDC-ACM `303a:82aa`, `/dev/ttyACM*` there: cydscreen finds it like a CYD |
| Full-speed USB-C (USB-Serial/JTAG, `303a:1001`) | **First flash** and the log (115200). Present even with blank firmware |

To tell them apart: on a PC, the full-speed one shows up at once as "USB JTAG/serial debug unit"; the high-speed one only
once this firmware runs.

## First flash

From any PC with esptool (`pip install esptool`), the board's full-speed port plugged in:

```sh
esptool --chip esp32p4 -p COM5 -b 921600 write_flash \
  0x2000 bootloader.bin 0x8000 partition-table.bin 0xF000 ota_data_initial.bin 0x20000 firmware.bin
```

(or `write_flash 0x0 cydscreen-p4-<version>-merged.bin`, or the same merged file in https://espressif.github.io/esptool-js/
at address 0x0). If it won't connect: hold BOOT, tap RESET, let go of BOOT. From the CardputerZero instead: set the CYD
board setting to **ESP32-P4 4.3in** and use the CYD Screen app's Tools → Firmware (needs a cydscreen package that
includes the P4 build). After that, updates go over the high-speed cable like a CYD's.

**App rollback (1.2.3).** An over-the-link update boots pending verify and marks itself valid at its first link with
cydscreen (a HELLO answered over USB, bulk or TCP, or an OTA_BEGIN); if it resets before that (a crash, a watchdog, a
brownout), the bootloader boots the previous firmware again. The log says "new firmware pending verify", "marked valid"
or "rolled back from ota_N". This lives in the bootloader, and an OTA updates only the app: a board gets rollback only
after its bootloader has been flashed once over the full-speed (serial) port with the full command above, from a 1.2.3
or later build. Until then a bad update can still leave it restarting.
Also 1.2.3: before every software restart (OTA_END, the C6's recovery) the high-speed USB detaches (tud_disconnect, 300 ms,
then the UTMI PHY and OTG HS controller reset; "USB detached before restart"): after 1.2.2's OTA the host's descriptor reads
kept failing until a power cycle.

## Build

```sh
. $IDF_PATH/export.sh
idf.py build                  # or: tools/stage.sh -> apps/cydscreen/firmware-bin/p4/ for the cydscreen package
idf.py -p /dev/ttyACM0 flash monitor     # the full-speed port
```

## What it does (CAPS)

| | Status |
|---|---|
| HELLO/PING, RECT (RLE), FILL, ZRECT (ROM tinfl), JPEG (hardware decoder), BACKLIGHT, STATUS, BAR, TOUCH_MODE, KEY, TOUCH, OTA, WIFI_SET/GET, SCAN, CAPS | Built, tested against cydscreen (`test/p4sim`) |
| RADIO / RADIO_GET (1.1.0): Wi-Fi and Bluetooth switches (NVS `cydradio`, both on by default); both off holds the C6 in reset | Built |
| BLE_SCAN (1.1.2): Bluetooth LE scan, NimBLE on the P4 over esp_hosted's HCI to the C6; BLE_RESULT per device (deduped by MAC, at most 200), then BLE_DONE | Built |
| VNC_START/STOP/SCAN/KEY/GET, VNC_STATE/RESULT/DONE (1.2.0, CAPS vnc): a VNC viewer (RFB 3.8, None and VNC auth; Tight with JPEG, ZRLE, CopyRect, Raw) scaled to fit by the PPA; touch is the mouse. 1.2.2: a JPEG whose width x height isn't a multiple of 8 (esp_driver_jpeg refuses those) decodes (its SOF padded to whole MCUs); a JPEG the decoder still refuses is logged with its geometry and turns JPEG off for that cast (SetEncodings again without it, a full update) instead of ending it | Built, tested against a fake RFB server in p4sim |
| VNC_LISTEN/ALLOWED/APPROVE, VNC_ALLOWED_R (1.2.0, CAPS vnc_listen, bit 31): Accept casts, VNC's reverse connection on TCP 5500 while the switch is on and Wi-Fi is up; an approve prompt on the board (20 s, then denied); devices allowed always (address and desktop name, up to 8) start at once. 1.2.2: a server asking for its VNC password gets the one saved for its address, else the prompt asks for it (typed on cp0's keyboard, masked, or sent with VNC_APPROVE; 60 s), saved only with Save and Always allow; SLEEP's CYD_WAKE_KEEP_WIFI keeps the Wi-Fi and the listener up asleep, and a cast coming in wakes the board and the host. 1.2.3: a saved password is used only for a device allowed always and only when the peer's MAC (its ARP entry at the accept) is the one it was saved from, else the prompt asks; nothing is saved for a relayed peer (the board's gateway, e.g. cp0's hotspot 10.77.0.1, or no ARP entry: "Relayed connection: not saved"); 1.2.2's saved passwords (no MAC) are dropped; Allow and Enter need a password (VNC_APPROVE NAKs RANGE without one); only ASKING or ON wakes a sleeping board, not a bare connection; only a cast's first refused JPEG is logged | Built, tested in p4sim with the fake RFB server dialling it |
| Backlight like the CYD: fades (~1 level/ms), boots dim (96 = 38%), panel off at 0, dims itself to ~10% after 60 s with no host; CPU 360→40 MHz when idle | Built |
| 64 KB packets, whole-screen rectangles, 6-key bar 800x50, status line | Built |
| SLEEP, VIEW stretch/zoom (PPA), MONITOR (C6 CustomRpc), DIAG, multitouch, audio, camera (H.264, `camera.c` kept), GPIO/Modbus | Not yet: not in CAPS, so cydscreen doesn't ask |

## The C6

The ESP32-C6 is the board's radio, running Espressif's esp_hosted slave over SDIO. `main/c6ota.c` starts it at boot
when a radio switch is on (log tag `c6`), reads its esp_hosted version and, when that is older than the image embedded
from `c6/network_adapter-2.13.1.bin`, updates it over SDIO (~11 s, once per power-on), then restarts the P4 so the C6
boots the new image. The OTA writes only the C6's other app slot, never its bootloader or partition table.

`c6/network_adapter-2.13.1.bin` was built from the esp_hosted component's own slave (`managed_components/
espressif__esp_hosted/slave`, 2.13.1, the version this host is built with), ESP-IDF 5.5.4, SDIO with streaming mode
(as the host), Wi-Fi and BLE over HCI, partitions as the board's C6 (`c6/partitions.c6board.csv`): copy the two files
from `c6/` into the slave folder, then `idf.py -B build -DIDF_TARGET=esp32c6
-DSDKCONFIG_DEFAULTS="sdkconfig.defaults;sdkconfig.defaults.esp32c6;sdkconfig.defaults.c6board" build` and take
`build/network_adapter.bin`. A new image: rename the file and the two `_binary_network_adapter_*` symbols in `c6ota.c`.

## Testing without the board

`test/` builds `main/cyd.c` for Linux with thin stand-ins (`test/shim`) and a pty for the USB port.
`apps/cydscreen/tests/test_p4_firmware.py` runs cydscreen's real code against it: handshake, CAPS, an 800x430 picture
(pixel-exact), NAKs, key bar, raw touch, wake touch, backlight, OTA with its MD5 check.

Panel, touch, high-speed USB, C6 Wi-Fi and JPEG streaming have run on the JC4880P443.
These observations apply to earlier hardware tests. They do not establish that 1.3.4 boots.

| File | |
|---|---|
| `main/cyd.c` | cydproto: packets, key bar, status line, waiting screen, OTA |
| `main/usb_cdc.c` | the high-speed port as CDC-ACM |
| `main/c6ota.c` | the C6: radio switches, held in reset when both are off, its esp_hosted update at boot |
| `main/ble.c` | Bluetooth LE: NimBLE over esp_hosted's HCI (VHCI), started/stopped by the C6 task; BLE_SCAN |
| `main/blescan.c` | a BLE scan's results: dedupe by MAC, name and company id from the advertising data, BLE_RESULT/BLE_DONE (also in p4sim) |
| `main/wifi.c` | cydscreen's Wi-Fi link through the C6: network + token in NVS, TCP 23456, mDNS `cyd-xxxxxx`, scan |
| `main/vnc.c` | the VNC viewer: the cast task, RFB 3.8 session and auth, Raw/CopyRect/DesktopSize, the remote framebuffer and its PPA scaling, touch as the mouse, reconnecting, Accept casts (the listener task, the approve prompt, the allowed devices) |
| `main/vncdec.c` | the VNC viewer's Tight (hardware JPEG, zlib basic, fill) and ZRLE decoders, over the ROM's tinfl |
| `main/display.c`, `touch.c`, `power.c`, `board.h`, `panel_init.h` | the board: DSI panel, GT911, backlight and power |
| `main/font.h` | DejaVu Sans 24px (`tools/genfont.py`) |
