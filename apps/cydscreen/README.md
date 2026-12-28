# CYD+ (cydscreen): a second screen for the CardputerZero

CYD+ gives the CardputerZero a second, touch screen. It works with these boards:

- the classic **Cheap Yellow Display** (ESP32-2432S028, "the CYD", 320x240), over Grove, USB serial or Wi-Fi;
- the **P4 big screen** (GUITION JC4880P443, ESP32-P4 + C6, 800x480), over high-speed USB or Wi-Fi. Its own guide:
  [hardware/jc4880p443/docs/GUIDE.md](https://github.com/elsattchmo/cardputerzero-apps/blob/main/hardware/jc4880p443/docs/GUIDE.md).

<table>
<tr>
<td width="50%"><img src="docs/shots/cyd-home.png" alt="CYD: Home in Apps mode"></td>
<td width="50%"><img src="docs/shots/p4-home.png" alt="P4: the big-screen Home"></td>
</tr>
<tr>
<td align="center">The CYD in Apps mode: Home</td>
<td align="center">The P4 big screen: Home</td>
</tr>
</table>

In this README, "cp0" means the CardputerZero, and "the board" means either screen.

## What it does

- **Mirror**: the board shows what cp0 shows, live, with a row of touch keys under it (Esc, arrows, OK) that work
  like cp0's own keys.
- **Extend**: the board is a second screen of its own; apps can open on it while cp0's screen keeps its own.
- **Swap**: an app on the board and the Menu on cp0, or the other way round.
- **Apps mode**: the board is a touch desktop for cp0's apps. **Home** shows the clock, battery, three stats with
  2-minute graphs, the network and four quick actions you pick (hotspot, Tailscale, any app). The **app grid** lists
  the apps installed on cp0: tap to open one on the board, hold to pin it, sort A-Z or by recent. **☰ Menu** sets the
  picture (1:1, Fill screen, Zoom, Full screen for apps that can use the whole screen) and opens Home or CYD settings.
- **Big-screen UI on the P4**: in Apps mode an 800x480 screen gets its own layout, drawn natively: a rail with
  **Home** (connections, live CPU, memory and network graphs, quick actions), **Apps** (5 across), **Net**, **Tools**
  (Cast, Wi-Fi scan, Bluetooth scan, Ping, Reach test) and **Settings**.
- **Sleep**: the board's backlight follows cp0's, and it sleeps after the time you set (shorter on battery) or below
  a battery level. Touching the dark board wakes cp0 and types nothing.

### Per board

| | Classic CYD | P4 big screen |
|---|---|---|
| Link | Grove UART (1.5 Mbaud, 2.5 with the PL011 overlay), USB serial (about 50 KB/s), Wi-Fi when the cable is out and it has its own power | USB high-speed bulk (about 28 full 800x480 frames a second, raw, no CRC); USB serial if libusb or permission is missing; Wi-Fi when the cable is out |
| Picture | 1:1, stretched or zoomed onto 320x240; JPEG or lossless compression | cp0's screen scaled by the board's 2D engine; the big-screen UI at 800x480 |
| Apps mode | Home and the 8-tile app grid (classic layout) | The big-screen cockpit (Layout: Auto or Big screen), or the classic layout (Layout: Classic) |
| Radio | Wi-Fi scan; listen-only Wi-Fi monitor (pcap) | Wi-Fi and Bluetooth switches; Wi-Fi scan; Bluetooth LE scan |
| Cast | - | **Cast**: a PC or phone running a VNC server shows on the board, its touch the mouse, cp0's keys forwarded (Fn+Del = Ctrl+Alt+Del). **Accept casts**: a PC or phone starts the cast to port 5500; a new device gets an approve prompt (Deny, Allow this time, Always allow) |
| Storage | - | microSD card: kept by the board, handed to cp0 as a USB drive on the same cable, or switched off to swap it |
| Power | From cp0 (Grove 5V or USB) or its own supply | About 1.6 W from USB; a LiPo on its IP5306 charger keeps it going without the cable. Sleeps at low battery |
| Diagnostics | `DIAG` (reset reason, loop stalls, crashes) | The board log survives a restart and records why it restarted |

Screenshots of the cp0 app's pages and what you can do over each connection: [the JumpBox guide](https://github.com/elsattchmo/cardputerzero-apps/blob/main/apps/jumpbox/docs/GUIDE.md).
More screenshots of the big screen are in the [P4 screen guide](https://github.com/elsattchmo/cardputerzero-apps/blob/main/hardware/jc4880p443/docs/GUIDE.md).

## Settings

Every setting is in `~/.config/cydscreen/settings.conf` (mode 0600; the service rereads it). Change them in any of
these places; all of them write the same settings and the service applies them live:

- **The CYD+ app on cp0**: pages **Pic**, **Conn**, **Touch** and **Power** (arrow keys: left/right for the
  page, up/down for the row, Enter to change). The P4-only rows show only while a board that has them is linked.
- **The big screen's Settings** (P4, Apps mode): the radios, the microSD card, the app order and the four quick
  actions. **Accept casts** is the switch on **Tools > Cast**.
- **jbweb's CYD page** (Settings), through the control socket below. It shows every setting, in the sections in the
  table.
- On the board in Apps mode, **☰ Menu** sets the Picture, and **Customise Home** (CYD) picks Home's stats, quick
  actions and the grid's order (`home_stats`, `home_actions`, `app_order`); holding a tile pins an app (`app_pins`).

<!-- generated from SCHEMA, DEFAULTS and GROUPS in host/cydscreen.py and PAGE_OPTS in app/main.c -->
| Setting (key) | Choices | Default | CYD+ app page | Big screen | jbweb CYD page | Boards |
|---|---|---|---|---|---|---|
| Setup (`setup`) | Grove, USB, Grove power + Wi-Fi picture, Own power + Wi-Fi | Grove | Conn | - | Connection | both (P4: USB) |
| Grove speed (`baud`) | Auto, 1.5 Mbaud, 2 Mbaud, 2.5 Mbaud | Auto | Conn | - | Connection | CYD (Grove) |
| Wi-Fi network name (SSID) (`wifi_ssid`) | text, up to 32 bytes | (empty) | Conn (Wi-Fi network row) | - | Connection | both |
| Wi-Fi password (`wifi_pass`) | text, up to 64 bytes | (empty) | Conn (Wi-Fi network row) | - | Connection | both |
| Wi-Fi radio (`wifi_radio`) | On, Off | On | Conn | Settings | Connection | P4 |
| Bluetooth radio (`bt_radio`) | On, Off | On | Conn | Settings | Connection | P4 |
| SD card (`sd_mode`) | Board, cp0 drive, Off | Board | Conn | Settings | Connection | P4 |
| Mode (`mode`) | Mirror, Extend, Swap, Apps, Off | Mirror | Pic | - | Picture | both |
| Picture (`fill`) | 1:1, Fill screen, Zoom, Full screen | 1:1 | Pic | - | Picture | both |
| Layout (`layout`) | Auto, Big screen, Classic | Auto | Pic | - | Picture | P4 (a CYD always gets the classic layout) |
| Encoding (`codec`) | Auto, Lossless, JPEG | Auto | Pic | - | Picture | both (P4: over Wi-Fi only; USB sends raw pixels). |
| JPEG quality (`quality`) | 60, 70, 80, 90 | 80 | Pic | - | Picture | both (P4: over Wi-Fi only) |
| P4 video FPS (`p4_fps`) | 20, 30, 45, 60 | 30 | Pic | Settings | Picture | P4 over Wi-Fi |
| P4 video (`p4_stream`) | Auto, Sharp, Balanced, Smooth, Performance | Auto | Pic | Settings | Picture | P4 over Wi-Fi |
| CYD board (`board`) | Auto, 2-USB ST7789, 2-USB ILI9341, Original, ESP32-P4 4.3in | Auto | Conn | - | Picture | both |
| Brightness (`brightness`) | 25%, 40%, 60%, 80%, 100% | 60% | Power | - | Display | both |
| Follow the screen (`follow_backlight`) | On, Off | On | Power | - | Display | both |
| Key bar (`key_bar`) | Shown, Hidden | Shown | Pic | - | Display | both |
| Status line (`status_line`) | Shown, Hidden | Shown | Pic | - | Display | both |
| Touch keys (`keys`) | On, Off | On | Touch | - | Touch | both |
| Touch to cp0 (`touch`) | Off, On | Off | Touch | - | Touch | both |
| Wake on touch (`wake_touch`) | On, Off | On | Power | - | Touch | both |
| Sleep after dark (plugged in) (`sleep_after`) | Never, 30 s, 1 min, 5 min, 15 min | 1 min | Power | - | Power | both |
| Sleep on battery (`battery_sleep_after`) | Never, 30 s, 1 min, 5 min, 15 min | 30 s | Power | - | Power | both |
| Screensaver (`screensaver`) | Off, Maze | Off | Power | - | Power | both |
| On battery (`battery_brightness`) | 20%, 30%, 40%, 60% | 40% | Power | - | Power | both |
| Battery low sleep (`battery_low`) | Off, <10%, <15%, <25% | <15% | Power | - | Power | both |
| Accept casts (`cast_accept`) | On, Off | Off | - | Tools > Cast (the switch) | Cast card | P4 |

Notes:

- **Setup** says how the CYD is powered and where the picture goes. A P4 board uses **USB**; with its Wi-Fi radio on
  and a Wi-Fi network set, the picture goes on over Wi-Fi when the cable is pulled, and back to USB bulk when it is
  plugged in. Switching a CYD to a Wi-Fi setup checks first that it joins the network.
- **SD card**: unmount the drive on cp0 before leaving **cp0 drive**; until then the board keeps it as a drive, and
  board firmware updates are refused.
- The control socket never returns the Wi-Fi password (it says only whether one is set).

## The control socket

The service listens on `/run/cydscreen/app.sock` (one JSON object a line in, one out; group `cydnet`). jbweb uses it;
nothing needs it. The full list and replies are in [jbweb control socket](#jbweb-control-socket-0110) below and in
[JBWEB.md](JBWEB.md).

| Commands | Do |
|---|---|
| `status`, `settings`, `set` | the link, board, firmware, fps, mode, radios, SD card and cast state; every setting with its schema; change one |
| `scan`, `ble-scan` | a Wi-Fi scan by the board; a Bluetooth LE scan (P4) |
| `sd` | the P4's microSD card: state, filesystem, size, free space |
| `cast-scan`, `cast-start`, `cast-stop`, `cast-resume` | Cast (P4): find VNC sources, start one (host, port, optional password), stop, resume the last |
| `cast-accept`, `cast-approve`, `cast-forget` | Accept casts (P4): the switch; answer a cast that is asking (deny, once, always, with a password if its server asks); forget allowed devices |
| `monitor`, `monitor-stop`, `monitor-state`, `captures`, `capture-read`, `capture-delete` | the CYD's Wi-Fi monitor and its pcap files |
| `firmware`, `firmware-update`, `bench`, `diag` | the bundled firmware and an update over the cable; a speed test; the CYD's diagnostics |
| `video`, `video-stop`, `video-state`, `video-pause`, `video-mute`, `video-volume`, `videos`, `sinks` | the video test |
| `screens`, `screens-keyboard`, `screens-close`, `screens-open`, `screens-move-up`, `top-key` | Apps mode: which app is where, the keyboard, open and close apps |
| `frame`, `touch` | what the board shows, and taps on it (jbweb's mirror) |

Try it on cp0: `echo '{"cmd":"status"}' | socat - UNIX-CONNECT:/run/cydscreen/app.sock`.

## Firmware for both boards

Both boards' firmware is **bundled in the package** (`/usr/share/cydscreen/firmware/`): CYD firmware for the three
CYD builds, and P4 firmware 1.2.4. There is nothing to build.

- **Update**: the CYD+ app's **Tools > Firmware** row (or jbweb's CYD page, or `cydscreen --update-firmware`)
  sends the bundled firmware over the live cable link (Grove or USB) when the board runs older firmware. Not on
  battery and not over Wi-Fi.
- **First flash**: a board without our firmware is flashed over USB with `esptool` (`sudo apt install esptool`). Set
  the **CYD board** row first. A P4 board is flashed through its **full-speed** USB-C (USB-Serial/JTAG); after that it
  runs on the high-speed port and updates over it.
- A package upgrade brings new firmware; the Firmware row then offers it.

## What you need

- A **CardputerZero** (M5Stack) with the stock launcher (APPLaunch) and the user `pi`.
- A **P4 big screen** (GUITION JC4880P443) and a USB-C data cable to its high-speed port: see
  [its guide](https://github.com/elsattchmo/cardputerzero-apps/blob/main/hardware/jc4880p443/docs/GUIDE.md). Or:
- A **CYD**, ESP32-2432S028. Which `platformio.ini` env fits which board:

  | Your board | Env |
  |---|---|
  | micro-USB + USB-C ports, ST7789 panel (most of them) | `cyd2usb` |
  | micro-USB + USB-C ports, ILI9341 panel (a white screen with the backlight on means this one) | `cyd2usb-ili` |
  | the original, single micro-USB port | `cyd` |

- A cable from the CardputerZero's USB-A port to the CYD: **A-to-micro** or **A-to-C**. A C-to-C cable does not
  power the CYD (its USB-C port has no CC resistors). Or a **Grove** cable, about twice as fast (see Reference).
- Internet on the CardputerZero while you install, to fetch the kernel headers.

## Install

On the CardputerZero, with the .deb from the GitHub Releases page:

```sh
sudo apt install ./cydscreen_0.34.1_arm64.deb
```

- The package builds the **virtual-screen module** (`cpzvfb`) for the running kernel, so the kernel headers
  (`linux-headers-rpi-v8` or `linux-headers-rpi-2712`), `make` and `gcc` are dependencies and apt fetches them. After a
  kernel update the module is rebuilt by a hook.
- The package adds the group `cydnet` and puts the users in it. A new group member gets the group at the next login,
  so log out and in again (or reboot) after the first install.
- It installs the **CYD+** app into the CardputerZero's menu and a small background service (a systemd user
  unit that talks to the CYD).
- A udev rule lets group `plugdev` open the P4 board's fast USB bulk link; the user that runs cydscreen must be in
  `plugdev` (pi is by default). Without it the board still works over its USB serial link, more slowly.
- The **CYD's firmware** is in the package. The app flashes it to the CYD for you (Tools page, Firmware row); there is nothing to build.

## First use

1. Plug the CYD into the CardputerZero's USB-A port. The CardputerZero's USB switch must be on **HUB** (host mode),
   its normal setting.
2. Open **CYD+** from the CardputerZero's menu. On its **Tools** page, the **Firmware** row puts the CYD's
   firmware on the CYD. A CYD that already runs our firmware is updated over the cable. A brand-new CYD is flashed
   over USB with `esptool` (`sudo apt install esptool`), and you first set the **CYD board** row in the CYD+ app to your board (the table above; `Auto` works once the CYD already runs our firmware).
3. The CYD shows "Waiting for the CardputerZero..." and then the mirrored screen with the six touch keys.

| What you see | Do this |
|---|---|
| White screen, backlight on | the board has an ILI9341: flash the `cyd2usb-ili` build |
| A colour negative | try the other build (`cyd2usb` vs `cyd2usb-ili`) |
| Red and blue swapped | change `TFT_RGB_ORDER` in that build's section of `firmware/platformio.ini` and rebuild |
| A key lights up at the wrong place | swap `TOUCH_X_MIN`/`TOUCH_X_MAX` (or the Y pair) in `platformio.ini`; the defaults are in `main.cpp` |

## Build from source

You build on a PC, then package on the CardputerZero (the app is native arm64 code).

**From Windows** (PowerShell, in the repo root):

```powershell
.\tools\device\cz.ps1 find 192.0.2.24      # once: your CardputerZero's IP address; saved for the later commands
.\apps\cydscreen\cyd.ps1 package            # builds the firmware here, the app and .deb on the device -> apps\cydscreen\dist\
```

PlatformIO lives in a Python venv at `<repo>\..\.tools\piovenv` (next to the repo, not inside it). To make it:
`python -m venv <repo>\..\.tools\piovenv`, then
`<repo>\..\.tools\piovenv\Scripts\python -m pip install --no-cache-dir platformio`.
Other `cyd.ps1` commands: `flash` (a CYD plugged into the PC), `flash-device` (flash through the CardputerZero), `test`,
`push` and `run`; the list is at the top of the script.

**From Linux** (or any machine with PlatformIO), as one flow:

1. Build the firmware for the three boards:

   ```sh
   for env in cyd2usb cyd2usb-ili cyd; do pio run -d apps/cydscreen/firmware -e $env; done
   ```

2. Assemble `apps/cydscreen/firmware-bin/` (git-ignored, so you make it):

   ```sh
   FB=apps/cydscreen/firmware-bin
   PIO=${PLATFORMIO_CORE_DIR:-$HOME/.platformio}      # where PlatformIO keeps its packages
   mkdir -p $FB
   sed -n 's/.*#define FW_VERSION "\([^"]*\)".*/\1/p' apps/cydscreen/firmware/src/main.cpp > $FB/VERSION
   for env in cyd2usb cyd2usb-ili cyd; do
     mkdir -p $FB/$env
     cp apps/cydscreen/firmware/.pio/build/$env/{bootloader,partitions,firmware}.bin $FB/$env/
     cp $PIO/packages/framework-arduinoespressif32/tools/partitions/boot_app0.bin $FB/$env/
   done
   ```

   `bootloader.bin`, `partitions.bin` and `firmware.bin` are build outputs. `boot_app0.bin` is not: it comes with the
   Arduino framework package. `VERSION` is the firmware's `FW_VERSION` from `firmware/src/main.cpp`, one line.
   The result:

   ```
   firmware-bin/VERSION
   firmware-bin/<env>/bootloader.bin   (and partitions.bin, boot_app0.bin, firmware.bin) for each of the three envs
   ```

3. Copy the repo, with `firmware-bin/`, to the CardputerZero (for example `rsync -a ./ pi@<ip>:cydscreen-src/`).
4. On the CardputerZero, in that copy, build the package (it only runs on arm64):

   ```sh
   sh apps/cydscreen/packaging/build-deb.sh
   ```

   The .deb lands in `apps/cydscreen/dist/`.

## Tests

From the repo root, on Linux or WSL:

```sh
make -C apps/cydscreen/app
make -C apps/cydscreen/screens all test
(cd apps/cydscreen && python3 -m unittest discover -s tests)
```

## The app socket

The service listens on a local Unix socket, `/run/cydscreen/app.sock`. Any local program in group `cydnet` can use it;
the JumpBox web app (jbweb) is one. Nothing needs it: cydscreen works without any client. The commands are in
[JBWEB.md](JBWEB.md).

## License

Our code is under the **PolyForm Noncommercial License 1.0.0**: you may use, change and share it, for any
noncommercial purpose, free of charge. You may not sell it, and you must keep the credit line (elsattchmo) when you
share it. The full text is in `LICENSE` at the top of the repo.

The CYD firmware has an exception for the LGPL 2.1 Arduino core it links, described in `LICENSE`.

The virtual-screen kernel module in `screens/kmod` is under **GPL-2.0-only**, as kernel modules must be. Third-party
parts (the TFT_eSPI and touchscreen libraries in the firmware, fonts, and others) keep their own licences, listed in
`packaging/copyright`.

## Reference

Everything below is detail for when you want to know how something works.

## How it is connected

**One USB cable** from the CardputerZero's **USB-A** port to the CYD's **micro-USB** port (or an A-to-C cable to
its USB-C port). It carries both power and data. The CardputerZero's USB switch must be on **HUB** (host mode), its
normal setting.

- The CYD's USB-C port has no CC resistors, so a **C-to-C cable does not power it**. Use A-to-C or A-to-micro.
- The CYD's USB serial chip (WCH CH340/CH9102) appears on the CardputerZero as `/dev/ttyUSB0`, in group
  `dialout`, which `pi` is in.
- The CYD draws roughly 100-150 mA with the backlight on (a common figure, not measured here). That should fit
  the USB budget, but it costs battery.

### Or over the Grove port (about 2× faster)

The firmware listens on USB and on Grove at once, and uses whichever link the host talks on.

| CardputerZero Grove | CYD CN1 (stock cable colour) |
|---|---|
| Black, GND | GND (black) |
| Yellow, G14 (TX) | IO27 (yellow) |
| White, G15 (RX) | IO22 (blue) |
| Red, 5V | not connected while the CYD is on USB. Without USB: to **P1 VIN** (never CN1) |

- CN1's 3.3V pin (red on the stock cable) stays unconnected.
- Yellow and white may be swapped. The CYD listens on IO27 and IO22 in turn, and drives the other pin only once it
  has heard the host, so the two transmitters never fight.
- The Grove signals are 3.3 V straight from the CM0 through an analog switch (schematic V0.6.1, U34), safe for
  the ESP32. `cydscreen --grove` puts the port in UART mode (`grove_fun`=0) and switches on its 5V
  (`grove_5v_out`; `--grove-no-power` leaves it off), both writable by `pi` through group `gpio`.
- G14/G15 is the Pi's mini UART (`/dev/serial0` -> `ttyS0`). It is free on cp0: no console, gpsd idle, and the
  PL011 is used by Bluetooth. No `config.txt` change is needed.
- The CYD's P1 connector is UART0, shared with its USB chip, so it is not used for data.

### Or over Wi-Fi, when the cable is out (firmware 0.8, app 0.7)

The CYD keeps showing the CardputerZero's screen when its cable (USB or Grove) is unplugged but it still has power
(a USB charger or power bank), and its touch keys keep working.

1. In the CYD+ app, page **Conn**: **Wi-Fi network**, Enter, type the network name, Enter, its password, Enter.
   Then **Setup: Grove power + Wi-Fi picture** or **Own power + Wi-Fi** (jbweb: CYD page, Settings, Connection). Use a network the CardputerZero is on too (its own hotspot, or the Wi-Fi it uses).
2. While the CYD is on a cable, the service hands it the network and a pairing token (`WIFI_SET`, once per change).
   Firmware 0.12 adds an optional last byte, `flags`; `CYD_WIFI_KEEP_OFF` (1) saves the network but leaves the radio off
   now and at boot (a cable setup: Wi-Fi activity was losing Grove serial bytes). `WIFI_INFO` then says OFF and still
   reports the saved SSID; an empty-SSID `WIFI_SET` still forgets.
   The CYD keeps them in flash (NVS), joins the network, and advertises `_cydscreen._tcp` by mDNS as
   `cyd-xxxxxx` (the last three bytes of its MAC). Every 10 s the service asks how its Wi-Fi is (`WIFI_GET`) and
   keeps its address (`cyd_ip`, `cyd_name` in the settings).
3. Unplug the cable: within a few seconds the service tries USB, then Grove, then the CYD's TCP port 23456. The
   same packets go over TCP, sent after the token. Plug a USB cable back in and the service goes back to the wire.
   If the stored address doesn't answer, it asks avahi (`avahi-resolve-host-name -4 cyd-xxxxxx.local`) when it is
   installed.
4. Back to a cable setup (**Grove** or **USB**) keeps the network on the CYD but switches its Wi-Fi off; an empty network name makes it forget the network (the next time it is linked).

- The Status page's Link row shows `Wi-Fi -58 dBm` while on Wi-Fi.
- Over Wi-Fi the CYD is not put into deep sleep: nothing but a touch could wake it (no reset line, no Grove wire).
  Its backlight still follows the CardputerZero's.
- Wi-Fi costs the CYD roughly 100 mA more while it is on (modem sleep is off, for the reply time).
- **Security:** the token keeps other devices on the network from drawing on the CYD or reading its keys: the CYD
  drops any connection that doesn't start with it (compared in constant time). The stream itself is **not
  encrypted**: the network's WPA2 protects it, so use a network you trust. The Wi-Fi password is stored on the CYD
  (NVS, readable by anyone who can read its flash) and in `~/.config/cydscreen/settings.conf`, which the service
  and the app write with mode 0600.
- Settings file comments are whole lines starting with `#` (so a password may contain `#`). Spaces at the ends of
  a password are lost.

### The CYD's own radio and raw touch (firmware 0.9, app 0.8)

- **Wi-Fi scan:** the CYD scans with its own radio (a second radio, in another place than cp0) and sends the
  networks back (`SCAN`, then `SCAN_RESULT` packets, unasked). Read-only: an ordinary active scan, no joining, nothing
  else sent. With the Wi-Fi link off, the CYD's radio is on for the scan only.
  - App, page **Tools**: **Wi-Fi scan (CYD)**, Enter: the four strongest networks (SSID, channel, dBm) show under
    the rows. The app touches `~/.cache/cydscreen/scan.request`; the running service asks the CYD on its live link
    and writes `~/.cache/cydscreen/scan.json` (format and use for a jbweb card: [JBWEB.md](JBWEB.md)).
  - Command line, service stopped: `cydscreen --scan-wifi` prints `WIFI <bssid> <rssi> <channel> <auth> <ssid>` per
    network, strongest first, then `OK n networks`.
- **Raw touch:** with **Touch to cp0: On** (page Touch, setting `touch`), touches on the picture go to cp0 as x,y in
  the CYD's screen coordinates (`TOUCH`, moves at most every 30 ms) instead of keys; the key bar still sends keys
  (with the bar hidden, the whole screen is picture). The service puts the last one in its status file
  (`touch_x`, `touch_y`, `touch_down`); no app uses it yet.
- No BLE yet: RAM on the CYD is to be checked once the Wi-Fi link has been measured on the device.

### Monitor mode (firmware 0.10, app 0.9)

The CYD's radio listens to everything on the air near it and sends the frames back over the cable; cp0 writes them to
a pcap file and summarises them (access points, clients and the networks they look for, deauth floods).

- **Listen only.** Promiscuous receive; the firmware never transmits while it runs (no injection, no deauth, no
  probes: there is no `esp_wifi_80211_tx` anywhere in it).
- **2.4 GHz only** (channels 1-13): the ESP32 has no 5 GHz radio. Hopping spends 250 ms on each channel, so a hop
  sees each channel about a thirteenth of the time; `--channel N` stays on one.
- **The Wi-Fi link drops while it runs** (the radio can't be on a network and listen on other channels), so it needs
  USB or Grove; asked over the Wi-Fi link, the CYD refuses. When the monitor stops, the Wi-Fi link reconnects if it
  was set up. A HELLO, a lost link, a new network (`WIFI_SET`) or sleep also stop it.
- **Headers by default (privacy):** the 802.11 MAC header of each frame, and for management frames the first 128
  bytes of the body (that is where SSIDs and the other information elements are). Payloads stay out unless asked
  for (`--full`: up to 256 bytes of each frame; on an open network that can be people's traffic).
- **Where captures go:** `~/captures/cyd-YYYYmmdd-HHMMSS.pcap` (the directory is made 0700, the files 0600: MAC
  addresses and the network names phones look for are personal data). Delete them when done.
- **Open them** with Wireshark (on the PC: copy the file over) or `tshark -r cyd-....pcap` (radiotap with channel and
  signal, then the 802.11 frame; no FCS). For example `tshark -r FILE -Y wlan.fc.type_subtype==0x0c` lists the
  deauthentications. Long frames are cut (headers mode, or 256 bytes): Wireshark marks them as such.
- App, page **Tools**: **Wi-Fi monitor (CYD)**, Enter: hop 1-13 for 60 s, Enter again: off. While it runs the rows
  below show the APs and clients heard, alerts and deauth frames, and the file name. The app writes
  `~/.cache/cydscreen/monitor.request`; the running service (linked by a cable) captures on its live link, the
  mirror paused meanwhile, and keeps `~/.cache/cydscreen/monitor.json` up to date every 2 s ([JBWEB.md](JBWEB.md)).
- Command line, service stopped: `cydscreen --monitor [--channel N | --hop] [--seconds S] [--pcap FILE] [--full]`:
  a summary line every 2 s (`ch 6: 12 APs, 5 clients, 0 deauth, 340 frames (0 dropped); ch1 3.0/s ...`), `ALERT`
  lines, then `OK n frames, d dropped, FILE`.
- **Alerts:** "deauth flood" when one BSSID has more than 10 deauthentication/disassociation frames within 10 s;
  "evil twin? check" when one SSID comes from BSSIDs of different vendors (the first three bytes of the MAC). The
  second is a hint, not proof: mesh systems and guest networks from other brands do it too.
- Busy air sends more than the cable carries (Grove especially): the CYD keeps the newest 48 frames and counts what it
  drops (`dropped` in the summary).
- **Own power + Wi-Fi (setup `wifi`, firmware 0.12):** the radio is the CYD's only link, so the capture is **stored on
  the CYD**: it leaves the network for the time asked, keeps the frames in a RAM ring (all the free heap less a 40 KB
  reserve, measured when it starts; the oldest go when it is full, counted as dropped), shows "Monitoring" with "the
  picture is back in N s" and live counts, then rejoins. A touch on the CYD's screen stops it early. The service links
  again, fetches the ring into `~/captures` and writes `monitor.json` as for any finished run. Meanwhile `monitor-state`
  says `{"state": "stored", "back_at": <Unix time>}`, `monitor-stop` says the CYD can't be reached until then, and busy
  stays `monitor`; if the CYD isn't back 60 s after that time: `{"state": "lost", "msg": "the CYD didn't come back"}`.
  The ring stays on the CYD until the next monitor or a restart, so a fetch cut short is tried again on the next link.

Protocol: `MONITOR` (on, channel, dwell, flags) starts and stops it; frames come unasked as `FRAME` packets (several
per packet), and every second a `MON_STATS` (channel, frames seen, sent, dropped). Stored (0.12): flag `STORE` (2) and
a trailing u16 seconds; afterwards `MON_INFO` (0x16) -> `MON_INFO_R` (0x8E: frames kept, dropped, ring bytes, state 0
none / 1 running / 2 done, the records' µs clock at the first frame heard) and `MON_FETCH` (0x15, u32 offset) -> `MON_DATA` (0x8D: offset, more, whole FRAME-format
records, up to 272 bytes a packet). See `firmware/src/cydproto.h`.

### Diagnostics (firmware 0.12.1 / 0.12.2, app 0.12.1 / 0.12.2)

For a CYD that goes quiet (both links silent, then back): `DIAG` (0x17) -> `DIAG_R` (0x8F), 145 bytes little-endian:
u8 format (4; formats 1, 2, 3 were the first 25, 33, 140 bytes), u8 reset reason (`esp_reset_reason_t`: 1 power-on, 3 software, 4 panic, 5-7 watchdogs, 8 deep sleep,
9 brownout), u32 boots (a counter in NVS), u32 uptime ms, u32 the longest main-loop pass in ms since boot and u8 what it
was doing (`CYD_DT_*`: uart, mdns, accept, tcp check/read/write, wifi, draw, jpeg, zlib, touch, scan, monitor, flash,
jpeg wait, or other), the same since the last `DIAG`, then u32 Wi-Fi disconnects since boot and u8 the last one's
reason (`wifi_err_reason_t`, e.g. 201 no AP found; our own disconnects when the radio goes off aren't counted), u32 the
longest time between two loop passes (the end of one to the start of the next: a starved loop task shows here) since
boot and u32 the same since the last `DIAG`. Format 3 (0.12.2): u32 free heap, u32 lowest free heap since boot, u32
the lowest of the boot before (kept in RTC memory through a panic reset), then the last crash from the core dump
partition (Arduino-ESP32's sdkconfig writes an ELF core dump to the 64 KB `coredump` partition of the default table on
a panic; the firmware reads its summary at boot and erases it): u8 state (0 none, 1 crash, 2 unreadable), u32 PC, u32
EXCCAUSE, u32 EXCVADDR, the task name (16 bytes), u8 backtrace depth, u8 corrupted, 16 x u32 backtrace. Format 4
(0.12.3): u32 largest free heap block, u8 UART begins refused for lack of heap. Older firmware NAKs it. It draws nothing on the CYD.

- After a crash, `cydscreen --diag` prints an `ADDRS pc bt...` line; on the PC, with the same build:
  `.\apps\cydscreen\cyd.ps1 crash <env> <the addresses>` (xtensa addr2line against `firmware.elf`) names the
  functions and lines. The handshake log line ends with `heap X KB (min Y KB, last boot's min Z KB)` and, after a
  crash, `last crash: <cause> in task <task> at <pc> (vaddr ...), backtrace ...`.

- The service logs `CYD diag: reset <reason>, boots N, up S s, max loop X ms (<tag>), recent Y ms (<tag>), max gap
  G ms (recent H ms), wifi drops N (last reason R)` after every handshake (asked with a 0.3 s wait on a cable, 1.5 s
  on Wi-Fi; "recent" is since the last ask, which the handshake's own ask restarts; firmware before 0.12.1: nothing).
  Socket command `diag`; command line `cydscreen --diag` (through the running service, else over the link the CYD
  answers on).
- 0.12.1 also: `MDNS.begin` is retried at most every 5 s (it was every loop pass while it failed); a TCP send that
  can't go within 300 ms drops the Wi-Fi client (`WiFiClient::write` waited up to 10 x 1 s, stalling USB and Grove
  too). The service's HELLO over Wi-Fi waits 6 s, 1.5 s a try (was 2 s, 0.5 s: a phone hotspot takes ~1 s to connect
  and has RTTs up to ~0.3 s); "Grove 5V on" is no longer logged when the 5V already was on (the kernel says 255, not 1);
  the 20 s Wi-Fi join window now starts at each Grove session's handover.

- 0.12.3: the crash it found (`LoadProhibited in task uart_begin`, Arduino-ESP32 2.0.17's `uartBegin` dereferencing
  NULL when a driver install fails): a Grove link that ended used to `end()` the UART and `begin()` it again, and with
  Wi-Fi up (~48 KB free, fragmented) the 32 KB receive ring no longer fitted. Now both UARTs are installed once at boot
  and never ended; a Grove link that ends only detaches its TX pin. A begin without room would be refused (DIAG).

- 0.18.1: Home's gauges become tiles with a 2-minute graph each; a **☰ Menu** (Picture 1:1 / Fill screen / Zoom, Home,
  CYD settings) replaces the Keyboard and Mode buttons; the CYD+ app can be opened on the CYD; **Exit** also ends
  helpers an app left running in the background; the maze is textured, with an FPS counter that sets its cap (5, 10,
  unlocked); Home uses far less CPU (the process scan, text drawing and screen reads were the cost).
- 0.18.2: the maze starts at 5 fps each time; CYD settings is in the Menu only when no app is open on the CYD.
- 0.18.3: Home and the maze use much less CPU; the maze runs faster (JPEG straight away, no change search).
- 0.18.4: Store and Calculator (built into cp0's own menu) can be opened on the CYD too.
- 0.18.5: cp0 Menu on the CYD runs cp0's own launcher there, so its built-in CLI, Python, Settings, SSH and games work on the CYD too.
- 0.18.6: the keyboard works in cp0 Menu on the CYD (the slot names its keyboard the way udev does, for libinput).
- 0.20.1: public release: licences, documentation addresses.
- 0.21.0: `frame` and `touch` on the control socket: jbweb's mirror shows what the CYD shows, in every mode, and its taps are the touchscreen.
- 0.22.0: Home stats for the CYD link, frame rate and uptime; reads (status, settings, frame, diag) no longer keep the CYD awake (only commands and `"use": true` do), and a **Sleep on battery** setting (default 30 s) on the Power page, while "Sleep after dark" is the plugged-in time.
- 0.22.1: the shared CYD pages have a Settings page that a host can turn on (JumpBox's CYD tab does); the CYD Screen app is unchanged.
- 0.22.2: the shared Settings page keeps its rows through a slow settings read and says where a setting with no choices (the SSID) is set; the CYD Screen app is unchanged.
- 0.23.0: the GUITION JC4880P443 (ESP32-P4, 4.3" 800x480) works as a cydscreen device over USB: found as 303a:82aa, mirror at 800x480, firmware updates over the link; its firmware (1.0.1) ships in the package.
- 0.23.1: on the P4 board the picture is scaled to its 800x480 screen (the board's 2D engine; firmware 1.0.2): fitted by default, or stretched with Picture: Fill screen; taps follow the scaling.
- 0.24.0: on 800x480 screens (the P4 board) a new Apps-mode layout: a rail with Home, Apps, Net, Tools and Settings; Home with connections, live CPU, memory and network graphs and quick actions; a 5-across Apps grid. It is drawn natively at full resolution with pycairo and sent as raw pixels over high-speed USB (board firmware 1.0.4). A new Layout setting (Auto, Big screen, Classic). The CYD is unchanged; its next firmware build picks up cydproto.h's faster CRC (identical output) and drops the unused cyd_feed_buf.
- 0.25.0: the P4 board's picture goes over a USB vendor bulk interface instead of its serial tty when its firmware has one (1.0.5, CAPS "bulk"; libusb via ctypes, the .deb now depends on libusb-1.0-0 and installs a udev rule for group plugdev); without libusb or permission it stays on the tty. `--bench-all` says which one it used. The P4 firmware 1.0.5 ships in the package.
- 0.25.1: faster picture to the P4 board over USB bulk: with firmware 1.0.9 (CAPS "no_crc") that link drops cydproto's CRC both ways (USB checks every packet itself), and raw pictures are cut into packet-sized bands in one step. The CDC tty, Wi-Fi and the CYD keep their CRC. The P4 firmware 1.0.9 ships in the package.
- 0.25.2: bundles P4 firmware 1.0.11: the board takes in pictures while it updates its panel (full 800x480 frames about 28 fps over USB bulk, from 23), and keeps the faster CRC-less session across USB suspend/resume.
- 0.26.0: the P4 board's radios (firmware 1.1.5, CAPS "radio" / "ble_scan"). New **Wi-Fi radio** and **Bluetooth radio** settings (Connection page, big Settings page, jbweb), sent to the board on link and when changed. In the USB setup with the Wi-Fi radio on and a network set, the board joins it: when the USB cable is pulled the picture goes on over Wi-Fi (also after a restart with the cable out: the board is remembered, and its name is looked up over mDNS when its address changed, avahi's tools not needed), and back to USB bulk when it is plugged in again. A Bluetooth LE scan: `cydscreen --scan-ble [SECONDS]`, the control socket's `ble-scan`, and Tools › Bluetooth scan on the big screen (the strongest 10, with name, MAC, signal and company id). `status` says `radio` and `ble_scan`. The P4 firmware 1.1.5 ships (OTA now erases as the image arrives) in the package. The CYD is unchanged.
- 0.26.1: the P4 board sleeps at low battery as a CYD does (firmware 1.1.8, CAPS "sleep": panel, backlight and radio co-processor off; woken by the screen coming on, a packet, or a touch), also when its picture goes over USB bulk. Before, it kept drawing full power until the CardputerZero browned out. The CYD is unchanged.
- 0.26.2: the P4 board's microSD card (firmware 1.1.9, CAPS "sd"). The board mounts it and reports it (size, filesystem, free space): `cydscreen --sd-info`, the control socket's `sd`, `status` `sd`, and the big screen's Tools title. A new **Share SD card** setting (Connection page, only for a board that has the slot) hands the card to cp0 as a USB drive on the same cable (a mass-storage interface beside the picture link, "no medium" while not shared, so the picture never drops); the board leaves the card alone meanwhile and mounts it again when sharing ends. The CYD is unchanged.
- 0.26.3: a P4 board unplugged while asleep is looked for again at once instead of waited on (P4 firmware 1.1.10 also tightens its sleep: the C6 always held while asleep, no stray wake key, SLEEP refused over Wi-Fi). The CYD is unchanged.
- 0.26.4: the microSD slot can be turned off: **Share SD card** becomes **SD card** (Board, cp0 drive, Off; also on the big Settings page). Off unmounts the card, releases the slot and cuts its power, so it can be swapped. The board keeps the mode across restarts (P4 firmware 1.1.11). Leaving "cp0 drive", and a board firmware update, are refused while cp0 still has the drive mounted: the reason is logged and shown in `status`; unmount it first. The CYD is unchanged.
- 0.26.6: bundles P4 firmware 1.1.17. Switching the radios off and on, and sleep, no longer restart the C6 (esp_hosted is never torn down once up: its 38 + 48 KB DMA pools could not be re-allocated after the SD card work, and the board crashed); a low-memory start ends as "radios failed" instead of a crash, with a 45 s watchdog. The board log survives a restart and records why it restarted. microSD: 512-byte sectors (every card was refused before), long file names, and GPT-partitioned cards. The CYD is unchanged.
- 0.27.0: Cast (P4 firmware 1.2.0, CAPS "vnc"): a PC or phone running a VNC server shows on the board over Wi-Fi, its touch the mouse, the Cardputer's keys forwarded (Fn+Del = Ctrl+Alt+Del). Tools › Cast on the big screen (sources the board finds over mDNS, saved ones, Add host[:port] and password, Resume last, Turn Wi-Fi on), the control socket's cast-scan / cast-start / cast-stop / cast-resume, status.cast. The password is never kept on cp0; the board keeps it only when asked. The P4 firmware 1.2.4 ships in the package (1.2.1: esp_hosted buffers in PSRAM; 1.2.2: JPEG size padding, incoming-cast passwords, listening while asleep; 1.2.3: app rollback, clean USB detach before restarts, saved incoming passwords bound to the device's MAC; 1.2.4: two requests in flight or ContinuousUpdates, Wi-Fi power save off while casting, cast stats in the board log). The CYD is unchanged.
- 0.27.0: Accept casts (P4 firmware 1.2.0, CAPS "vnc_listen"): the PC or phone starts the cast (VNC's reverse connection: droidVNC-NG "reverse connection", TightVNC "attach listening viewer", x11vnc -connect) to the board's port 5500. Setting `cast_accept` (off by default; the switch on the Cast page and jbweb's Cast card), sent to the board at link and on change. A device not allowed yet gets an approve prompt on the board (Deny / Allow this time / Always allow, 20 s, then denied); one allowed always (its address and desktop name: a convenience, not a proof of who it is) starts at once; the Cast page's Allowed devices and jbweb forget them. Control socket: cast-accept, cast-approve, cast-forget; status.cast gains `accept`, `allowed`, `incoming` and the state `asking`. Also: closing the CYD's app during a cast reports success; a Cast row that needs a password opens Add with its address; "Board Wi-Fi off" only when it is.
- 0.27.0 (with P4 firmware 1.2.2): an incoming cast whose server asks for its VNC password (droidVNC-NG does, reverse connection or not) no longer fails: the board uses the one it saved for that address, else asks (status.cast `needs_password`; type it on the Cardputer, masked on the board's prompt, Enter allows, Esc denies; or cast-approve's new `password` and `save`, saved on the board only with "always"). The password is passed on, never logged or kept on cp0. An idle sleep with Accept casts on keeps the board's Wi-Fi and listener up (screen off only) and a cast coming in wakes it; a low-battery sleep still pauses everything. The board's JPEG fix (sizes the decoder refused; a refused JPEG now turns JPEG off for that cast instead of ending it) ships in the bundled firmware.
- 0.27.0 (with P4 firmware 1.2.3): cast-accept and the other cast ops answer "no board linked" instead of failing when no board is linked. The bundled firmware rolls back a bad update by itself (once its bootloader is flashed over the serial port), uses a saved incoming-cast password only for an allowed device at the MAC it was saved from (never through a relay), and needs a password before Allow.
- 0.26.5: `cydscreen --ota` (service stopped) also refuses while cp0 has the board's microSD drive mounted. P4 firmware 1.1.12: a microSD slot that failed to start is tried again (SD card setting sent again, or a re-probe at most every 5 s). The CYD is unchanged.
- 0.25.3: bundles P4 firmware 1.0.12: a quiet USB bulk link keeps its CRC-less session (no more "bad CRC" refusals after 3 s without a picture), and a cydscreen killed mid-picture no longer leaves the board deaf to the next one until it is replugged. The host writes the USB end-of-transfer marker for full-speed packet sizes too, says "bulk" instead of a baud rate for that link, and gives up at once when the board is unplugged during the handshake. The CYD is unchanged; its next firmware build picks up the table CRC in cydproto.h (identical results).
- 0.20.0: Home, revision 3: pick its 3 stats and 4 quick actions (hotspot, Tailscale, any app) in Menu › Customise Home; buttons look pressable, information flat; no battery gauge; pin apps (hold a tile) and sort the grid A–Z or by recent.
- 0.19.2: Python opens on the CYD (the launcher refused an app whose command has arguments); a CYD badge marks the apps that are on the CYD only.
- 0.19.1: an upgrade unloads the old virtual-screen module, so the new build is the one that runs.
- 0.19.0: Full screen in the Picture menu for apps that can use the CYD's whole 320x240 (the Terminal first); a tap in the top-right corner brings the Menu back.

- 0.18.0: Apps mode gets a Home screen (see "Apps mode: Home and Apps" below), a Screensaver setting and the
  version on Home's detail page ("cydscreen 0.18.0"). Firmware 0.15.10 adds `CYD_BAR` (hide or show the button bar).

- 0.17.1: first Apps-mode start waits for the virtual screen's permissions; apps with a relative Exec start on the CYD; no
  FBIOBLANK error; Screens page lists up to 40 apps.

- 0.17.0: packaging for a second desktop on the CYD (Apps mode itself comes later). The package now also installs
  `cpzs-slot` (setuid root, 4750 root:cydnet, in `/usr/lib/cydscreen/`: gives our launcher a virtual screen and input
  of its own), `cyd-launcher` (our touch launcher for the CYD), and the sources of the `cpzvfb` kernel module, a
  virtual 320x170 screen identical to the built-in one (`/usr/src/cpzvfb-0.17.0/`). The module is built on the device
  (hence the kernel headers, `make` and `gcc` dependencies) by postinst and by a hook for each later kernel
  (`/etc/kernel/postinst.d/cydscreen-vfb`), and put in `/lib/modules/<kernel>/updates/`. It is **not** loaded at boot:
  `cpzs-slot` loads it (`modprobe cpzvfb`) on the first Apps-mode start, and it stays loaded until reboot (nothing
  unloads it). If the build fails the install still succeeds,
  with a warning, and Apps mode says "the virtual screen isn't available". `/run/cydscreen-top` (root 0755) is made
  at boot. No firmware change. In Apps mode, while the CYD has cp0's keyboard, its picture has a 3-px green frame
  (on the columns and rows the CYD shows, in 1:1, Fill screen and Zoom) and the status line says "Keyboard: here";
  on hand-back the frame flashes white for 1 s, and each hand-over shows a 1 s label ("Keyboard: here" / "Keyboard:
  cp0").
- 0.15.12: links play smoothly and in sync. YouTube throttles cp0 to ~67 KB/s (no JavaScript runtime for yt-dlp), and
  360p plus full sound left little room: ffmpeg made ~14 of its 30 fps. Links now take 240p H.264 and the smallest sound
  stream, reconnect when dropped, and with a sound output there is no `-re`: the sound device's clock paces ffmpeg, so
  a stall pauses picture and sound together (with `-re` on each input the sound ran on). Files with sound too.
- 0.16.0: video controls. A tap on the CYD's picture during a video shows a bar drawn by cp0 (pause/play, mute,
  volume -/+, stop, and "0:42 / 9:56 · vol 60 %"); it hides 4 s after the last tap. Pause stops ffmpeg (SIGSTOP) with a
  sound output, or restarts a file/link at the paused spot (`-ss`) without one. Mute and volume (0-150 %) act on this
  video's own sound stream only. A playing video keeps the CYD awake (swap mode lights cp0's LCD meanwhile); paused,
  the normal sleep rules apply. cp0's app has a Video page (start a pattern, a file from ~/Videos or a link; the same
  controls); jbweb 0.7.0 has them too. No firmware change.
- 0.15.11: a link says what it is doing while it starts (~15-20 s on cp0): "finding the video (about 15 s)…" while
  yt-dlp works, "starting…" until the first frame; before, the page said only "Playing" with nothing on screen.
- 0.15.10: YouTube links play again. YouTube now serves picture and sound separately (no small combined format, at
  least without a JavaScript runtime for yt-dlp), so `worst` found nothing ("Requested format is not available").
  Links now take H.264 up to 360p plus its own sound stream, falling back to any video up to 360p, then to combined
  formats. A video that ends in an error is also logged. (0.15.9's raw TCP reads measured no faster: that time is lwIP's.)
- 0.15.9 (firmware 0.15.9): the CYD reads TCP raw (`lwip_recv`, up to 2 KB a call), as it already sent. Through
  WiFiClient each 1436-byte fill cost an ioctl, a recv and two copies (~10 ms of a Wi-Fi frame). The token is read raw too,
  so no bytes are ever left in WiFiClient's buffer.
- 0.15.8: less work on cp0 per video frame (the service was at 99% of a core at 16 fps): a video frame's change is found
  by comparing rows (~0.1 ms) instead of `dirty_rects` (~8 ms), and Pillow unpacks RGB565 itself (`BGR;16`) instead of
  numpy (~2.4 ms a band less). Firmware unchanged (0.15.7).
- 0.15.7 (firmware 0.15.7): core 1 spent ~20 ms of each Wi-Fi frame on TCP (DIAG format 7): reads in 256-byte pieces (now
  2 KB) and a `connected()` check on every pass (now every 50 ms). With that gone and flash at 80 MHz, the bands are
  even again (0.15.4's 38% top band undone).
- 0.15.6 (firmware 0.15.6): `DIAG` format 7 (234 bytes) adds the main loop's own time per part (TCP read, JPEG, draw...)
  since the last `DIAG`, to see where a frame's time goes; the `diag` command shows it as `parts_ms`.
- 0.15.5 (firmware 0.15.5): flash at 80 MHz (DIO) instead of esp32dev's 40 MHz. Code runs from flash through the cache,
  and with both cores decoding and Wi-Fi up, cache misses are frequent. The CPU stays at 240 MHz, the ESP32's maximum.
- 0.15.4: over Wi-Fi the top band (core 0's) is ~38% of a frame (64 of 170 rows) instead of half: core 0 also runs the
  network and decoded ~1.5x slower a row (0.15.3: 58 ms for its 80 rows, core 1 under 39 ms for 90). Cables keep halves.
  Service only; firmware 0.15.3.
- 0.15.3 (firmware 0.15.3): the cores keep their bands. A frame's top band that came while core 0 was still on the last
  one was decoded by core 1 after waiting, core 0 then idle, and the cores swapped bands every frame (0.15.2: 12.5 fps,
  each core busy ~45 of 69 ms). Now core 1 waits the moment out and core 0 takes it.
- 0.15.2 (firmware 0.15.2): JPEGs are decoded on both cores in the Wi-Fi memory profile too. It decoded on core 1 alone
  there (65 ms a full-size frame over Wi-Fi, 86% of each frame); with Wi-Fi up the profile has ~130 KB free, room for
  the core-0 worker's ~34 KB. A stored monitor capture in this profile is ~34 KB smaller for it.
- 0.15.1: over Wi-Fi up to 4 packets (two frames) are in flight, and frames stay in flight across the service's pass:
  only a control-socket job (scan, firmware, monitor...) waits for them first. The CYD then finds the next frame waiting
  when it finishes one. A still screen still has its last replies checked (a refused frame is sent again).
- 0.15.0: the picture is pipelined across frames: the next screen is read and encoded while the CYD still decodes the
  last one (before, every frame waited for all its replies first). Over Wi-Fi each reply is a round trip, so that wait
  was most of a frame. Firmware unchanged (0.14.2).
- 0.14.2: the scan works: Arduino gave up on it after 4 s, just before it ended, and the CYD said "0 networks"; it now waits
  for the real end (up to 7 s), and a scan that does fail says so (`SCAN_RESULT` with a count of 0). A failed Wi-Fi join
  says why, from the CYD's last drop reason: "can't see it" (no AP found) or "wrong password".
- 0.14.1: `DIAG` format 6 (166 bytes) adds the station: `esp_wifi_connect`'s result at the last begin (-1: no
- 0.34.1: the package carries the P4 firmware last tested on a board, 1.3.3.
- 0.34.0: the app is called **CYD+** (it was CYD Screen; the package is still `cydscreen`). The built-in keyboard's symbols work in the app's text fields.
  SSID), the uptime of that begin and of the last station event, that event, `WiFi.status()` and the
  join-watchdog restarts. Seen on a device: "connecting" for minutes, no attempt on the air and no event. Now the
  connect is done (and recorded) by the firmware itself; a begin followed by 15 s without any station event restarts
  the station; and `WiFi.persistent(false)` keeps Arduino from writing the Wi-Fi config to flash on every begin (a
  failed write made `begin` return before connecting). The service keeps the CYD awake for 45 s (was 10 s) after a
  control command: jbweb's page polls on a thread pool it shares with every module, so its requests can be further
  apart than 10 s. When the CYD goes to sleep from a dark screen, the log says how long the page had been quiet.

### Apps mode: Home and Apps (firmware 0.15.10, app 0.18)

In Apps mode the CYD is a second desktop for cp0's apps. It opens on **Home** (revision 3, app 0.20): the clock and
battery, three stats (CPU, temperature and free memory by default, each with a graph of the last 2 minutes; load and
uptime, and since 0.22 the CYD link, its frame rate and its uptime, can be picked too), one network line (Wi-Fi, Tailscale, Ethernet) and four quick actions. What you can press is a
raised button (a panel with an accent bar along its bottom); information is flat. The quick actions default to the
JumpBox hotspot and Tailscale (lit while on; turning either off asks first; dim when jumpboxd isn't running) and the
JumpBox and LinkProbe apps. Menu › **Customise Home** changes each stat and action slot (a tap steps to the next
choice) and the grid's order (A–Z or Recent); the settings are `home_stats`, `home_actions`, `app_order`, `app_pins`
and `app_recent` in settings.conf. Warnings turn amber (memory below 150 MB free, temperature from 70 C) and red (80 MB,
the launcher's floor; 80 C). Missing data shows a dash, never an old value.

- **Apps** opens the grid of cp0's apps, eight to a page (four across, two rows), with previous/next page buttons and **Home**. A tap starts
  the app on the CYD; holding a tile for 0.6 s pins it (pinned apps come first, with a pin mark) or unpins it.
- **☰ Menu** (on Home and under an app): the Picture setting (**1:1**, **Fill screen**: the app stretched to the whole
  screen, **Zoom**: stretched, keeping its shape, cropped), **Home** (while an app is open) and **CYD settings** (the
  CYD+ app, opened on the CYD). A tap outside the menu closes it.
- **The app frame.** A running app sits at 1:1 under a status line (clock, battery, memory, temperature, and who has
  the keyboard) with a button bar below: Exit, Keys and ☰ Menu. Menu › **Home** leaves the app running and goes back to
  Home (its Apps button becomes "◀ <app>"); **Exit** closes it, with anything it started (helpers that detached too:
  SIGTERM, SIGKILL after 3 s). A tap on the app gives it the keyboard; Ctrl+Alt+Tab hands it back.
- **The key strip.** In the frame, **Keys** gives the keyboard to the CYD: the button bar becomes a strip of arrows,
  OK and Esc, and a green 3-px frame shows that the CYD has the keyboard. The last button hands the keyboard back to
  cp0 and the frame flashes white for 1 s. At 1:1 the frame goes around the app; elsewhere around the whole screen.
- There is no dragging, swiping or scrolling: only taps (and the existing hold).
- **Maze** (a small surprise): tap the clock on Home 5 times within 3 s. A maze to walk through starts; any tap or key
  stops it, except a tap on the FPS counter in its top-right corner, which sets the frame cap: 5 (default), 10,
  unlocked. It never starts while an app is open on the CYD.
- **Screensaver** (Power page of cp0's app, and `screensaver` in the settings): `off` (default) or `maze`. With `maze`
  the maze starts after half of "Sleep after dark (plugged in)" ("Sleep on battery" while cp0 runs on battery) without any touch, and the CYD then sleeps as usual. With it set to Never it never starts.
  Only commands keep the CYD awake: reads (status, settings, frame, diag, ...) count only with `"use": true` (jbweb's CYD
  page and the screen mirror send it; Home's and JumpBox's polls don't), so a dark CardputerZero lets the CYD sleep.

Firmware 0.15.10 is the one that hides and shows the button bar with one packet (`CYD_BAR 0x18`, answered with an ACK)
without touching the picture mode or the touch mode. On older firmware Apps mode still works, but hiding the bar
restarts the link with a new HELLO (a short flicker), and the Firmware row on the Tools page of cp0's app
says "Update: seamless Apps mode" (update the CYD for a seamless Apps mode). The package carries 0.15.10: install it with the Firmware row on the Tools page.

### Memory profiles (firmware 0.13, app 0.13)

The ESP32-WROOM-32 has no PSRAM. Once Wi-Fi and lwIP are up they take ~55 KB of heap. With the cable buffers sized for
2.5 Mbaud picture bursts, the free heap was 50 KB but the largest free block only ~1 KB, and the TCP picture link
failed. So the CYD picks a layout at boot from its saved network:

| | CABLE (no network, or KEEP_OFF) | WIFI (a network saved, radio on) |
|---|---|---|
| Grove UART ring | 32 KB | 8 KB |
| Grove packet buffer | own 26 KB | shares the USB/TCP one (26 KB, static) |
| USB UART ring | 8 KB | 8 KB |
| JPEG on core 0 (job copy 16 KB, strip 10 KB, task 8 KB) | yes | no (core 1 only) |
| heap left for Wi-Fi + TCP + mDNS | ~105 KB free, largest block ~33 KB (measured, before Wi-Fi) | ~84 KB more: ~190 KB before Wi-Fi, ~135 KB with Wi-Fi up (estimate) |

- A `WIFI_SET` that changes the profile (radio on <-> off, or forget) is ACKed and saved, then the CYD restarts. The
  service expects this: it logs "the CYD restarts into its Wi-Fi (cable) memory layout", links again and goes on with
  the handover. The Setup page's join check allows 10 s more for it. The same profile never restarts.
- `HELLO_ACK`'s panel byte has bit 1 (`CYD_PANEL_WIFI_PROFILE`) set in the WIFI profile. The service then sends the
  picture stop-and-wait over a cable (window 1), so the 8 KB Grove ring only has to cover the loop's latency. OTA
  chunks (4 KB) are stop-and-wait anyway.
- `DIAG` format 5 adds the profile and the largest free block at boot (before Wi-Fi). Compare it with the largest
  block now.

### Speed, measured on cp0 (2026-11-29, `cydscreen --bench`)

| Full screen, again and again | USB (CH340) | Grove at 1.5 Mbaud |
|---|---|---|
| Noise, 109 KB/screen (nothing compresses) | 43 KB/s, 0.4 fps | **92 KB/s, 0.9 fps** |
| Colour bars, 4 KB/screen (like an app UI) | 6.5 fps | **10.5 fps** |
| One flat colour (round trips only) | 131 packets/s | **189 packets/s** |
| CPU busy (whole device) | 5–9% | 5–12% |

- **USB is capped at about 50 KB/s at any baud rate** (52 KB/s at 2 Mbaud, 49 at 921,600). The bottleneck is the
  CardputerZero's USB host feeding a 12 Mbit/s CH340 through the hub.
- **Grove at 2 Mbaud links up, but now and then a whole packet never reaches the CYD.** Neither side counts a
  UART error, so the cause isn't found yet. At 2.5 Mbaud, even the first packet after switching fails. 1.5 Mbaud
  ran about 5,000 packets clean, so it is the default (`--baud` to try others).
- With small packets, the per-packet round trip (stop-and-wait) limits the speed more than the line rate does.

### P4 side Grove cable (0.33.1, experimental)

Use P4 1.3.3 or later with CONFIG_P4_GROVE_UART, CONFIG_P4_GROVE_CN2 and
CONFIG_P4_JP1_INPUTS enabled. On the JC4880P443 V1.0, CN2 is socket 7
in the manufacturer photo. Its four contacts are VIN (leave open),
GPIO37 TX to CP0 G15 RX, GPIO38 RX from CP0 G14 TX and ground.
Verify pin numbers and signal levels before fitting the unpowered cable.
Remove the Grove red conductor and insulate it. JP1 stays available as
ten read-only inputs. The previous 1.3.1 bench image uses JP1 instead.
Select Connection > Setup > P4 CN2 data only on the CP0. This uses
the side UART with CRC and one packet in flight. The two ends start at
1.5 Mbaud. The package carries the tested 1.3.3 image.
It stays at 1.5 Mbaud even if a faster speed is selected. A truncated
frame on that firmware can be cleared with bounded CRC ping packets.
The experimental 1.3.4 build negotiates faster speeds and returns to 1.5
after 2.5 seconds of silence. Grove speed sets the requested rate.
Auto video starts at 400x240 and caps playback at 20 FPS on Grove.
It adapts JPEG quality and resolution to the measured frame sizes.
Sharp keeps the full 800x480 image.

Select P4 Auto for USB first, then CN2, then saved Wi-Fi. Set up Wi-Fi
first with its radio enabled. Auto probes for returning cables without
turning on the Grove supply. To test CN2 with USB attached, select
P4 CN2 data only instead.
Use separate power. Leave Grove 5V disconnected. The classic Grove and
Grove power + Wi-Fi options enable the power output and are unsuitable.
Choose Own power + Wi-Fi to return to wireless. Advanced > GPIO shows
the JP1 inputs advertised by the firmware. See the P4 DOCK notes for
pin assignments and the preflight checks.

### Screen controls (0.31.0)

On the CP0, press M to switch Easy and Advanced or change Controls on Status.
Use left and right for pages, up and down for rows, Enter to advance and
Backspace to step back. The live screen determines the available settings.
Advanced adds Touch, Tools and Diagnostics and reveals additional settings
on Picture, Connection and Power. Long lists scroll with the selection.

In Apps mode on the P4, open CYD+ or Settings for touch controls.
Easy has Quick and Home. Advanced adds Video, Power, Touch and Device.
The mode is shared with the CP0. Device > All controls opens the keyboard app.
Choose Sharp and Full for fixed 800 x 480 video. New player sessions default
to Full on the P4. An explicit Half selection overrides the profile.

Slow idle apps is on by default. Change it under Advanced > Device on the
P4 or Advanced > Power on the CP0. Apps mode checks quiet screens at most
5 times per second after 2 seconds and twice per second after 8 seconds.
Touch, key input or sustained frame changes restore the normal app rate.
From 0.31.1, the P4 Apps limit of 5 FPS applies only while discharging.
Touch releases trigger a fresh read immediately, even at the idle rate. Identical pictures
are skipped. This changes host capture and transmission, not panel scanout.
Video playback and the maze retain their own timing.

### P4 video (0.31.0)

On P4 firmware 1.3.0 or newer, 30 FPS video over Wi-Fi requests a four-slot
presentation queue. It starts with a 100 ms cushion and holds the last
picture when a frame is late. This adds video latency and does not delay
CP0 audio. USB, 20/45/60 FPS, menus and older receivers keep immediate playback.
A new picture size can be queued alongside the previous size. Stopping
video or losing the connection discards pending frames.

For a paired P4, choose **Own power + Wi-Fi** in Connection to keep sending video over
Wi-Fi with USB connected for power. Setup **USB** still prefers USB when available.
Choose **P4 video** on Picture or tap the row in the P4 Settings screen.

Full video now scales directly to the P4 JPEG dimensions. Fixed modes use
FFmpeg at the chosen size until the next play. Auto fits native YUV frames
to the current target using libswscale when available. The 800x480 test
pattern stays the same across modes. Other aspect ratios retain black bars.
P4 firmware 1.2.7 centres reduced JPEGs and expands 480x288 exactly to
800x480 using a 5:3 pixel mapping on both axes.

Firmware 1.2.7 includes the 1.2.6 startup change.
This extends fast retries for a missing hotspot through 150 seconds of board
uptime, including the case where JumpBox needs a second attempt to start.

On a brief P4 Wi-Fi interruption the player keeps its clock running for up to
35 seconds. It shows the latest frame when the same paired screen reconnects.
Stopping playback, a mode or peer change, or timeout cancels this recovery.
The direct JumpBox link tries the saved address first during startup, then
resumes normal address discovery.

**P4 video FPS** selects 20, 30 (default), 45 or 60 for the next video or test pattern.
Restart playback after changing the rate. Higher settings cannot create new detail
in a slower source. USB video on a compatible P4 uses the same profiles and encoder. Other boards
keep their 30 fps player. SPI remains a separate bench transport.
The P4 test pattern shows player FPS, video dimensions, profile and target,
plus average and maximum intervals between player frames over the last
measurement window (about one second). These exclude panel scanout.
P4 firmware 1.2.8 keeps the previous picture on screen between Auto sizes.

Auto uses native updates for isolated edits. At 45 or 60 fps it starts video at
480x288. At 20 or 30 fps it starts at 640×384 and steps down
to 480×288 or 400×240 if frames slow down. It steps back up after sustained faster
frames and restores lossless native detail after 0.4 seconds of stillness.
Sharp uses 800×480, Balanced 640×384, Smooth 480×288 and Performance 400×240.
These sizes apply to full 800×480 sources. Choose Full in Video to compare modes.
Half stays at 400×240. The P4 scales each reduced picture on the board.

The service uses the CM0 JPEG encoder at /dev/video31. Lossless mode, the tap bar,
unsupported sizes and encoder failures use the existing picture path. The LCD
mirror keeps its source resolution. Use firmware 1.2.7 for full-screen Smooth playback.

### Encodings and pipelining (firmware 0.3, `--codec`, `--window`)

- **FILL** for one colour, **ZRECT** (zlib level 1 on the host, inflated by the ESP32's ROM `tinfl`) for the
  rest: lossless, and it replaces RLE.
- **`--codec auto`** (the default): a change that zlib leaves above 6 KB and that JPEG makes at least 2× smaller
  (photos, wallpapers, gradients) goes as **JPEG** (`--quality`, default 80; Pillow on the host, TJpg_Decoder
  on the CYD). Once the screen has rested for 0.4 s, that area is sent again losslessly, so text and edges end up
  exact. Small changes (typing, menus) always go lossless.
- **Pipelining:** up to 2 packets in flight. Only the packets queued behind the one being decoded have to fit in
  the CYD's 16 KB receive buffer (`QUEUED_BYTES` = 14000). A 20 KB packet behind another one overflowed it.
- The CYD's decode and draw time comes back in every PONG ("CYD busy" in `--bench`).

Measured over Grove at 1.5 Mbaud (cp0, 2026-11-29), with the lock screen's photo wallpaper (3,081 colours):

| Encoding | Bytes/screen | Full screens/s | Limit |
|---|---|---|---|
| RLE, stop-and-wait (0.2) | 75 KB | 1.3 | the wire |
| zlib, 2–3 in flight | 46 KB | 3.1 | the wire (95%) |
| JPEG q90 | 20 KB | 3.9 | too big to pipeline |
| **JPEG q80 (auto)** | **10 KB** | **11.5** | the CYD (90% busy decoding) |
| JPEG q70 | 8 KB | 12.2 | the CYD |

Colour bars (flat, like an app screen): RLE stop-and-wait 10.5 fps, then zlib 21.4 fps with one packet in flight
and **29.1 fps with 2** (the CYD 90% busy). Host CPU stays at 12–24% of the whole device. Python RLE took 284 ms on
the photo frame; zlib takes 18 ms and JPEG 4–7 ms.

### Video (firmware 0.14, app 0.14)

The video test (jbweb's CYD page, `video` on the app socket) is whole-screen motion, so the link is the limit: at
full size a frame is ~16 KB of JPEG (Grove 8.8 fps, Wi-Fi via a phone hotspot 5.8 fps, 2026-12-03). Two things make
each frame cheaper, for the video source only (normal mirroring is unchanged):

- **Half resolution** (`picture: "half"`, the default): ffmpeg scales and letterboxes to half the picture area
  (160x96 for 320x192, 160x120 without the key bar) and the CYD draws every pixel 2x2. No new packet: it is `VIEW`
  zoom (firmware 0.7.2+) with half the area's height, the picture centred at x 80, so every RECT/ZRECT/FILL/JPEG is
  doubled by the same drawing code. Firmware 0.14 sends each source row once for both screen rows (one address
  window) and skips the division for an exact 2x. Firmware older than 0.7.2 gets full size. About 4x less data and
  JPEG decoding per frame; the display still gets the whole 320 wide area.
- **JPEG only** (`quality`, default 50; the page offers 40 / 50 / 70): every change goes as JPEG at that quality with
  4:2:0 chroma (TJpgDec decodes 2x2 sampling), no zlib try first and no lossless "refine at rest" pass.

`video-state` adds `frame_bytes` and `frame_ms` (host time per frame, send to last ACK), and `cyd_ms` / `worker_ms`
(the CYD's decode and draw time per frame on its main loop / core-0 JPEG worker, from a PONG every 2 s): `cyd_ms`
close to `frame_ms` means the CYD limits, otherwise the link does. Also `half` and `quality`.

Measured (test pattern, 30 fps from ffmpeg; fill in on the device):

| Link | full, q80 auto (0.13) | half, q50 | full, q50 | KB/frame (half q50) | CYD ms/frame |
|---|---|---|---|---|---|
| Grove | 8.8 fps | | | | |
| Wi-Fi (phone hotspot) | 5.8 fps | | | | |

### The PL011 on Grove, and the CYD tuned (firmware 0.3.3)

- **`dtoverlay=miniuart-bt`** in `/boot/firmware/config.txt` (cp0, 2026-11-29; backup
  `config.txt.bak-cydscreen`; undo: delete the line and reboot) moves the Pi's full UART, the PL011
  (`/dev/serial0` -> `ttyAMA0`), onto G14/G15, and Bluetooth onto the mini UART. Bluetooth still came up (hci0).
  The host uses **2.5 Mbaud** on `ttyAMA*` and 1.5 on the mini UART. With a 48 MHz UART clock, 3 Mbaud doesn't
  link. The mini UART's packet loss at 2 Mbaud is gone: 0 errors on either side over thousands of packets.
- **The CYD's UART interrupts run on core 0** (the driver is started from a task pinned there). On core 1, JPEG
  decoding and the display DMA delayed them long enough to overflow the 128-byte FIFO at 2 Mbaud and more.
- **Display SPI at 80 MHz** (CYD2USB build). The `55 MHz` setting had really been 40 MHz (the ESP32 divides
  80 MHz by whole numbers). Watch for: `-U` in `build_flags` comes after every `-D`, so it can't override a
  shared define.
- **JPEG blocks go to the display by DMA** (two 16×16 buffers), overlapping with decoding. zlib rectangles stay
  on the blocking push: their DMA version measured slower.
- **Host:**
  - JPEG pieces stay under 14 KB, so q90 pipelines too.
  - The screen is read every 30 ms while it changes and every 100 ms when idle (before: always 100 ms, a 10 fps cap).
  - JPEG uses q60 while the screen keeps changing.
  - A lost reply is recovered (PING re-sync and a whole-screen resend) instead of reconnecting.
  - `--report` logs frames/s, the time per frame and the key-to-screen time.

Grove, lock-screen photo and colour bars, `--bench` (frames per second):

| | 0.2: RLE, 1.5 Mbaud mini UART | 0.3.0 | **0.3.3: PL011 2.5 Mbaud** |
|---|---|---|---|
| Photo, JPEG q80 | — | 11.5 | **15.9** (the CYD: 55 ms/screen) |
| Photo, JPEG q90 | — | 3.9 | **8.4** |
| Photo, lossless | 1.3 | 3.1 | **~4.8** (wire: 222 KB/s) |
| Colour bars, lossless | 10.5 | 29.1 | **46.1** |

In real use (mini UART at 1.5 Mbaud, 0.3.2): 25–30 frames/s while scrolling through the launcher and apps, 10–19 ms
per frame, and 12–58 ms on average from a CYD key to the updated screen.

Left: an occasional bad CRC at 2.5 Mbaud with no UART error on either side (a bit flipped on the jumper wires;
recovered in milliseconds), and JPEG decoding on the CYD (~50 ms of the 55) as the limit. A second decoder on
core 0 for half of each picture would be next.

### The EXT (Cap) header: findings and plan

| EXT route | Speed | Verdict |
|---|---|---|
| USB4 on header pins 1/3 (`ext_usb_gpio_fun`), 5V OUT | the same CH340, ~43 KB/s | frees the USB-A port, no faster |
| UART on G14/G15 | the same UART as Grove | no gain, and it can't be used together with Grove |
| **SPI0 CE1** (G11 SCLK, G10 MOSI, G9 MISO, G7 CS1) -> `/dev/spidev0.1` | measured below | **the fast route: planned** |

All EXT signals pass through 33 Ω resistors and level shifters (TXB0104 for SPI) powered from `EXT_3V3`, which
only exists while `ext_5v_out` is on (`pi` can switch it, group `gpio`). The LCD shares SPI0 (CE0, 60 MHz), so the
CYD side must use chip select.

`/dev/spidev0.1` writes as `pi` on cp0 (512 KB in 4 KB writes, DMA, LCD running):

| SPI clock | 4 MHz | 8 MHz | 10 MHz | 16 MHz | 20 MHz | 32 MHz |
|---|---|---|---|---|---|---|
| KB/s | 481 | 959 | 1,185 | 1,804 | 2,346 | 3,295 |
| CPU (this process) | 1% | 2% | 2% | 4% | 5% | 6% |

The limit is the ESP32's SPI slave: about 10 MHz on remapped pins, maybe more on its native VSPI pins. That is
still about 13× Grove. The CYD needs three inputs (SCLK, MOSI, CS). CN1 only has two (IO22, IO27), so one of
these is needed:

1. **A microSD breakout ("sniffer") in the CYD's card slot** (preferred). It brings out the native VSPI pins:
   IO18 SCLK, IO23 MOSI, IO19 MISO, IO5 CS. With MISO the CYD can also answer over SPI, so no second link is needed.
2. A second JST 1.25 mm 4-pin cable for P3 (IO35 as SCLK), with IO27 MOSI and IO22 CS on CN1, and replies and
   keys over USB.

Firmware plan: touch moves to software SPI, which frees VSPI for the slave. For each rectangle the host announces
N bytes, the CYD queues 4 KB DMA receive buffers, the host clocks them out of `/dev/spidev0.1`, and the CYD
checks the CRC, draws it and answers.

## jbweb control socket (0.11.0)

jbweb runs as its own user and can't read pi's home, so the service listens on **`/run/cydscreen/app.sock`**
(Unix stream socket, 0660; the directory comes from `/usr/lib/tmpfiles.d/cydscreen.conf`, 0750 pi:cydnet; postinst
puts `jbweb` in `cydnet`). Without that directory (an old install) the service runs as before, without the socket.

One JSON object a line in, one a line out, in order, many per connection. Every reply has `"ok"`; when false,
`"err"` says why. Over 4 KB, bad JSON or wrong types: `ok: false` (never a crash). Commands:

| cmd | does |
|---|---|
| `status` | version, link (usb/grove/wifi/none), port, fw, fw_bundled, board, screen, fps, mode, busy (none/scan/ble-scan/monitor/firmware/bench), on_battery, touch, firmware (OTA progress), radio, ble_scan |
| `settings` / `set` (`key`, `value`) | every setting of the app's pages with a schema (choices and the app's names); set is checked as the app's saves are and applied live. The Wi-Fi password comes back as `""` with `"set": true/false` in its schema entry |
| `scan` | a Wi-Fi scan by the CYD on the live link; replies with the networks (up to 8 s) |
| `ble-scan` (`seconds` 1-30, default 10) | a Bluetooth LE scan by the board (CAPS `ble_scan`, the P4); replies after it with `at` (unix time) and `devices`, strongest first: `mac` ("aa:bb:..", as written), `addr_type` (public/random), `rssi`, `company` (id or null), `name` ("" none). `status` has `radio` and `ble_scan` (true when the linked board has them); the radio switches are the settings `wifi_radio` and `bt_radio` |
| `monitor` (`hop`, `channel`, `seconds` 10-3600, `full`), `monitor-stop`, `monitor-state` | a capture on the cable link, as from the Tools page; on setup `wifi` stored on the CYD and fetched when it is back (`state`: `stored` with `back_at`, or `lost` with `msg`) |
| `captures`, `capture-read` (`name`, `offset`, `len` up to 65536: base64), `capture-delete` | `~/captures`; names `cyd-YYYYmmdd-HHMMSS.pcap` only |
| `firmware`, `firmware-update` (`force`) | the bundled firmware over the live cable link (not on battery, not over Wi-Fi, not when current unless `force`); progress in `status` |
| `bench` (`seconds` 1-10) | whole screens over the live link: fps, kbit/s, ping ms |
| `diag` | the CYD's diagnostics (firmware 0.12.1): `diag` has reset, boots, uptime_s, max_loop_ms/tag, recent_loop_ms/tag (since the last ask), wifi_drops, wifi_reason |
| `video` (`source` pattern / `file:<name>` / `url:<link>`, `sink`, `picture` half/full, `quality`), `video-stop`, `video-state` | the video test; state adds `paused`, `muted`, `volume`, `position_s`, `length_s` (null when unknown), `sound` |
| `video-pause` (`paused`), `video-mute` (`muted`), `video-volume` (`step` ±1 or `percent` 0-150) | without the field pause/mute toggle; volume steps 10 %. Mute/volume need a sound output |
| `videos`, `sinks` | the playable files in ~/Videos; the sound outputs and the default |
| `screens` | mode Apps: `apps_mode`, `keyboard` (cp0/cyd), `top` (`app`, `id`, `frozen`: the CYD not connected), `cp0` (`app`), `apps` (`id`, `name`: the CYD's list), `error` |
| `screens-keyboard` (`to` cp0/cyd/toggle), `screens-close` (`which` cp0/cyd/both), `screens-open` (`id`), `screens-move-up` | the keyboard to a screen; close an app (SIGTERM, SIGKILL after 3 s: unsaved work is lost; replies at once); open an app on the CYD (refused with one open there); close the cp0 app and open it on the CYD (refused when it isn't in the CYD's list) |
| `top-key` (`code` 1-767, `value` 0/1/2) | an evdev key event to the app on the CYD |
| `cast-scan` (`seconds` 1-10, default 3), `cast-start` (`host`, `port` default 5900, `password` optional, `save`), `cast-stop`, `cast-resume` | Cast (the P4, CAPS `vnc`): scan replies `at`, `sources` (`name`, `host`, `ip`, `port`), `saved` (`host`, `port`, `name`) and `network` (`state`, `ssid`, `ip`; no scan while not joined). Errors: `this board has no Cast`, `a cast is on: stop it first`. The password goes to the board only (kept there with `save`), never logged, saved or returned. `status` has `vnc` and `cast` (`state` idle/connecting/on/failed/asking, `why`, `reason`, `host`, `port`, `name`, `w`, `h`, `saved_pw`, `saved`; null without Cast) |
| `cast-accept` (`on`), `cast-approve` (`answer` deny/once/always), `cast-forget` (`addr` and `name` as listed, or `all`: true) | Accept casts (the P4, CAPS `vnc_listen`): the setting `cast_accept`; the answer to an incoming cast that is `asking` (as on the board's prompt); forgetting devices allowed always (replies `allowed`). Errors: `this board can't accept casts`, `no cast is asking`, `no such device`. `status.cast` has `accept` (null when the board can't), `listening` (the board listens now: not while its Wi-Fi is down, it sleeps or it is short of memory), `allowed` (`addr`, `name`), `incoming` (the cast came in: `host` is its address, `port` 0) and the state `asking` |

Try it on cp0: `echo '{"cmd":"status"}' | socat - UNIX-CONNECT:/run/cydscreen/app.sock`.

The CYD as cp0's second network (cyd0, firmware 0.11.0 / cydscreen 0.10.0) was dropped in 0.11.1 before release: the
serial link (~1.5-2 Mbit/s) is too slow for a bridge, so the CYD's radio is for scan, monitor and the screen link only.

## Pieces

| | |
|---|---|
| `firmware/` | PlatformIO project for the CYD (TFT_eSPI + XPT2046_Touchscreen). Draws what the host sends, sends touches back |
| `firmware/src/cydproto.h` | the wire protocol: packets, CRC, RLE (plain C) |
| `host/cydscreen.py` | runs on the CardputerZero, Python 3 standard library only: reads the LCD framebuffer, sends what changed, turns touches into key presses |
| `tests/test_cydscreen.py` | host tests against a fake CYD: handshake and baud fallback, RLE, dirty rectangles, NAK recovery, keys |
| `host/pclink.py` | link test for a CYD plugged into a PC (pyserial): `cyd.ps1 test` |
| `cyd.ps1` | Windows helper: `flash`, `test`, `push`, `run` |

### How it works

- The host reads the framebuffer (`/dev/fb_lcd`) 10 times a second, the same way jbweb's screen mirror does.
  It finds the 10-row bands that changed, and the 16-pixel columns within them. Only those rectangles are sent,
  RLE-compressed; a one-colour area goes as a single FILL. A full screen is 108 KB raw, and flat app screens
  should compress to a small part of that (not measured on real screens yet). At 2 Mbaud, 20 KB takes about 0.1 s.
- Each packet is CRC-checked and acknowledged before the next one goes out. A damaged packet makes the host
  send the whole screen again.
- The link starts at 115200 baud and the host asks for **2 Mbaud**, falling back to 921600, 460800, then 115200.
  With no packet for 3 s the CYD drops back to 115200 and shows "Waiting for the CardputerZero...". Unplugging,
  replugging or restarting either end recovers by itself.
- The CYD's backlight follows the CardputerZero's: when the LCD dims, the CYD dims too. Touching the dark CYD
  sends a lone Shift press that wakes the CardputerZero and types nothing.
- The touch keys send the same key codes as the built-in keyboard (the arrows arrive as F/X/Z/C, as jbweb found).
  They are **written into the built-in keyboard's own device** (`/dev/input/cardputer-zero-internal`), so every
  program reading it sees them as typed. That matters because the launcher (`M5CardputerZero-APPLaunch`) reads
  only that device: keys on a separate virtual keyboard (uinput) never reach it, and the apps only look for
  jbweb's. `pi` can write there through group `input`, so no setup and no sudo are needed. At start, cydscreen
  checks (pressing nothing) that the keyboard has every code it sends. `--uinput` uses a virtual keyboard,
  `cydscreen-keys`, instead.
- The protocol draws rectangles anywhere on the 320x240 panel. An "extended screen" mode, with apps drawing their
  own content, needs only a new source on the host side.
