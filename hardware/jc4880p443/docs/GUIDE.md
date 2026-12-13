# The P4 big screen: user guide

The **GUITION JC4880P443** is a 4.3" 800x480 touch screen built on an ESP32-P4, with an ESP32-C6 for Wi-Fi and
Bluetooth. With our firmware it becomes the **CardputerZero's second screen** (we call the CardputerZero "cp0"): a
full touch interface for cp0's apps and network tools, a fast mirror of cp0's own screen, and a wireless screen
your PC or phone can **cast** to.

This guide starts with getting it working. Reference sections for power users come after that.

![The big screen's Home page](shots/home.png)

## Contents

1. [What it is](#what-it-is)
2. [Shopping list](#shopping-list)
3. [Connecting it](#connecting-it)
4. [Battery](#battery)
5. [First start](#first-start)
6. [The big-screen interface](#the-big-screen-interface)
7. [Settings reference](#settings-reference)
8. [microSD card](#microsd-card)
9. [Wi-Fi and Bluetooth](#wi-fi-and-bluetooth)
10. [Cast: your PC or phone on the board](#cast-your-pc-or-phone-on-the-board)
11. [Accept casts: let a PC or phone start the cast](#accept-casts-let-a-pc-or-phone-start-the-cast)
12. [Power and sleep](#power-and-sleep)
13. [Updating and recovery](#updating-and-recovery)
14. [Pinout and I/O](#pinout-and-io)
15. [Troubleshooting](#troubleshooting)
16. [Features and versions](#features-and-versions)

---

## What it is

The CardputerZero already works with the classic "Cheap Yellow Display" (CYD, ESP32-2432S028) as a second screen.
The P4 board does the same job with much more of everything:

| | Classic CYD | P4 big screen (JC4880P443) |
|---|---|---|
| Screen | 2.8", 320x240 | 4.3" IPS, **800x480** |
| Touch | Resistive, one point | Capacitive (GT911), multi-touch |
| Processor | ESP32 | ESP32-P4 (2 cores, 360 MHz, 32 MB PSRAM, 16 MB flash), hardware JPEG decoder and 2D engine |
| Link to cp0 | USB serial (about 50 KB/s) or Grove (about twice that) | **USB 2.0 High Speed**: full 800x480 frames uncompressed at about **28-30 fps** |
| Interface on the screen | cp0's mirror, small Apps layout | Big-screen interface drawn at full resolution: Home, Apps, Net, Tools, Settings |
| Wi-Fi | ESP32's 2.4 GHz | ESP32-C6, Wi-Fi 6, 2.4 GHz only |
| Bluetooth | ESP32 | Bluetooth LE (BLE 5) on the C6, with a scan tool |
| microSD | Slot | Slot, can be handed to cp0 as a USB drive |
| Cast (show a PC or phone) | No | **Yes**, VNC over Wi-Fi, touch works as the mouse |
| Battery charger | None used by cydscreen | IP5306 charger, battery on CN4 |
| Connectors | USB, Grove (CN1), P1 power | 2 x USB-C, JP1 2x13 header (11 free GPIO), UART, RS485, I2C, speaker, camera |

## Shopping list

| Item | Notes |
|---|---|
| **CardputerZero** (M5Stack) | With the stock launcher. Its USB switch on **HUB** (host mode), the normal setting |
| **GUITION JC4880P443** | `JC4880P443C_I_W` is the **open** version (the bare board, glass 114.4 x 66.8 mm). `JC4880P443C_I_W_Y` comes with Guition's **back shell** (117.01 x 69.41 mm, 13.8 mm deep, 4 x 2 mm holes). The electronics are the same |
| **USB-A to USB-C data cable** | Short, and able to carry data (some cheap cables are charge-only). This is the easiest link |
| microSD card (optional) | Formatted **FAT32** if the board itself should read it (see [microSD card](#microsd-card)) |
| 1S Li-ion/LiPo cell (optional) | With a protection circuit, for CN4. Read [Battery](#battery) first: small cells need care |
| A PC with esptool 5.x (first flash only) | Or esptool 5.x in a Python venv on cp0. See [First start](#first-start) |

3D models of both versions, for designing a case: [mech/README.md](../mech/README.md).

## Connecting it

### Which USB-C is which

The board has **two USB-C ports, and they are not the same**:

| Port | What it is | Use it for |
|---|---|---|
| **High-speed port** | The P4's own USB 2.0 High Speed (480 Mbit/s). Shows up as `303a:82aa` once our firmware runs | **The link to cp0**: picture, touch, keys, settings, firmware updates, the microSD drive |
| **Full-speed port** | The chip's built-in USB serial/JTAG (12 Mbit/s). Shows up at once as "USB JTAG/serial debug unit" (`303a:1001`), even with blank firmware | **First flash, recovery, and the live log** (115200 baud). Too slow for the picture |

Plugged into the full-speed port only, the board stays at "Waiting for the CardputerZero...". Check the silkscreen
next to the connectors; the [I/O reference](../io-reference.html) has a drawing of the back of the board.

### The cable

**Option 1, USB-A to USB-C (recommended).** cp0's **USB-A** port to the board's **high-speed** USB-C. This works
with any USB-A to USB-C data cable: it carries power and data.

**Option 2, USB-C to USB-C.** cp0's left USB-C port to the board's high-speed port. A USB-C power source only switches
its 5 V on when the other end pulls the cable's **CC** line to ground through a **5.1 kΩ** resistor (that is how
USB-C says "a device is here, give it power"). If your C-to-C cable leaves the board dark, there is no such resistor
on the board's side of the link: use an A-to-C cable, or an adapter or cable end that has the resistor.

A home-made C-to-C link is wired like this:

| cp0 end | Board end |
|---|---|
| VBUS (5 V) | VBUS (5 V) |
| GND | GND |
| D+ | D+ |
| D− | D− |
| CC | not connected through: at the board end, CC to GND through **5.1 kΩ** |

**Option 3, a 6-pin flat flex cable (FFC).** For a built-in link (for example inside a case), USB can run over a short
6-pin FFC between two small adapter boards. The pin order is symmetric:

| FFC pin | 1 | 2 | 3 | 4 | 5 | 6 |
|---|---|---|---|---|---|---|
| Signal | 5V | GND | D+ | D− | GND | 5V |

- Because the pins are symmetric, power and ground land in the right place whichever way round the cable goes.
- **But D+ and D− swap** if the cable reverses the pin order. FFCs come as **type A** (contacts on the same side at
  both ends) and **type B** (contacts on opposite sides). Pick the type your two adapters need so pin 3 meets pin 3. A
  swapped pair means no USB device appears, but nothing is damaged.
- Keep the current to about **1 A**: that is the limit of a small FFC and its connectors.

### Power budget

The board draws about **1.6 W** at normal brightness (5 V, about 320 mA), mostly the backlight. Everything on cp0's
USB, Grove and EXT ports shares **under 3 W** on average. Ways to stay within it:

1. Keep the default **Brightness** (60%) and the **On battery** cap (40%); see [Settings reference](#settings-reference).
2. Fit a battery on the board's CN4, so the board carries its own load (read [Battery](#battery) first).
3. Power the board separately (any 5 V on its other USB-C or CN2 pin 1) and use cp0's cable for data.

Without any of these, expect brown-outs at full brightness, especially with Ethernet or other USB devices on cp0.

## Battery

The board has an **IP5306** charger and a battery connector, **CN4** (pin 1 BAT+, pin 2 BAT−). With a 1S Li-ion or
LiPo cell (3.7 V, with a protection circuit) the board runs from its own battery, rides through cable pulls (which
the [Wi-Fi fallback](#wi-fi-and-bluetooth) needs), and cp0's battery lasts longer.

**Check before you plug in:**

- **Polarity.** Red and black on these small plugs are often swapped between suppliers. Match + and − to the marks at
  CN4 with a meter. A reversed cell can destroy the charger.
- **Charge current.** This is the plain IP5306, without the I2C control version: the firmware can't set its charge
  current. It charges as fast as the chip allows (it handles about 2.4 A in total), which suits a large cell, not a
  small one.
- **Small cells (for example a BL-5C phone battery, or anything under about 1000 mAh) shouldn't sit on CN4.** Charge
  them with a **separate charger module** whose current you set, such as a **TP4056** module with its programming
  resistor (Rprog) changed to about 0.5C of the cell. Common TP4056 values:

  | Rprog | Charge current |
  |---|---|
  | 10 kΩ | 130 mA |
  | 5 kΩ | 250 mA |
  | 3 kΩ | 400 mA |
  | 2 kΩ | 580 mA |
  | 1.2 kΩ | 1000 mA (the module's default) |

- **cp0's port.** With a flat battery the IP5306 may pull more than cp0's port should give. Check with an inline USB
  meter; if it is high, give the board its own 5 V and use cp0's cable for data only.
- The board's port toward cp0 only takes power in: the board's battery can't charge cp0.
- The battery sense pin (GPIO53) reads about 4.2 V even with no cell fitted, so don't trust it as a "battery
  present" check.

## First start

### 1. Install cydscreen on cp0

On the CardputerZero, with the `.deb` from the GitHub Releases page:

```sh
sudo apt install ./cydscreen_0.27.0_arm64.deb
```

This installs the **CYD Screen** app, a small background service, and **the P4 board's firmware** (in
`/usr/share/cydscreen/firmware/p4/`). Log out and in again (or reboot) after the first install. The full install notes
are in [apps/cydscreen/README.md](../../../apps/cydscreen/README.md).

### 2. Flash the board once (a new board)

A new board runs Guition's demo, which doesn't speak to cp0. It needs our firmware once, over the **full-speed** port,
with **esptool 5.x**. After that, every update goes over the cable from cp0.

> Don't use the `esptool` from cp0's apt (version 4.7) for the P4 board. Use esptool 5.x: on a PC
> (`pip install esptool`), or in a Python venv on cp0.

**From cp0** (needs internet once for pip):

```sh
python3 -m venv ~/esptool-venv
~/esptool-venv/bin/pip install "esptool>=5"
```

Plug the board's **full-speed** port into cp0 (or a PC), find its port (`ls /dev/serial/by-id/` on Linux shows a
"USB_JTAG_serial_debug_unit"; on Windows it is a COM port in Device Manager), then:

```sh
cd /usr/share/cydscreen/firmware/p4
~/esptool-venv/bin/esptool --chip esp32p4 -p /dev/ttyACM0 -b 921600 \
  --before default_reset --after hard_reset write_flash \
  --flash_mode dio --flash_freq 80m --flash_size 16MB \
  0x2000 bootloader.bin 0x8000 partition-table.bin 0xF000 ota_data_initial.bin 0x20000 firmware.bin
```

On a PC, copy the four files from that folder first (for example with `scp`) and use `-p COM5` (your port). If it won't
connect: hold **BOOT**, tap **RESET**, let go of BOOT, and try again. This full flash also installs the bootloader
that can [roll back a bad update](#updating-and-recovery).

### 3. Plug it in

1. Unplug the full-speed cable. Plug the board's **high-speed** port into cp0's **USB-A** port.
2. The board fades up dim and shows **"Waiting for the CardputerZero..."**, then cp0's screen mirrored at 800x480,
   with a touch key bar (Esc ◄ ▲ ▼ ► OK) at the bottom.
3. Open **CYD Screen** on cp0. On its **Picture** page set **Mode** to **Apps** to get the big-screen interface
   below. **Layout** stays on **Auto**.

| Mode | What the board shows |
|---|---|
| Mirror (default) | cp0's own screen, scaled (Picture: 1:1, Fill screen, Zoom or Full screen) |
| Extend | A second screen of its own: apps can open on it while cp0's screen keeps its own |
| Swap | An app on the board and the Menu on cp0, or the other way round |
| **Apps** | **The big-screen interface** (this guide) |
| Off | Nothing |

## The big-screen interface

In mode **Apps**, the board has its own interface, drawn at full 800x480. The **rail** on the left goes to Home, Apps,
Net, Tools and Settings. Everything is touch; cp0's keyboard also drives it.

**Layout** (CYD Screen app, Picture page) picks the interface: **Auto** (the big one on an 800x480 board, the default),
**Big screen** (always), or **Classic** (the CYD's 320x240 layout, scaled up).

### Home

![Home](shots/home.png)

- The clock, cp0's uptime, cp0's battery and its temperature.
- **Connections**: Wi-Fi, Tailscale, Hotspot and Ethernet at a glance, with the latest network event. Tap it for Net.
- **CPU**, **Memory free** and **Network** traffic over the last two minutes.
- **Four quick actions** on the right: switches (Hotspot, Tailscale) or apps. Choose them in Settings; while an app
  runs, the first one becomes "Back to <app>".

### Apps

![The app grid](shots/apps.png)

All of cp0's apps, 15 to a page. **Hold** a tile to pin it (a star; pinned apps come first and fill empty quick
actions). A **CYD** badge marks an app that runs on the second screen only. Tap a tile to open the app on the board.

### Net

![Net](shots/net.png)

cp0's network in detail: Wi-Fi and signal, uplink, Tailscale, hotspot and clients, VLAN profiles, Ethernet, recent
events, and every interface with its address, full subnet mask and live traffic.

### Tools

![Tools](shots/tools.png)

| Tool | What it does |
|---|---|
| **Cast** | Show a PC or phone on the board: [Cast](#cast-your-pc-or-phone-on-the-board) |
| **Wi-Fi scan** | The networks in range, scanned by the board |
| **Bluetooth scan** | Bluetooth LE devices nearby (a 10 s scan by the board) |
| **Ping**, **Reach test** | Open LinkProbe (is a host answering; which services answer, and how fast) |

The title line shows the board's microSD card ("microSD 29.7 GB FAT32, 21.4 GB free").

### Settings

![Settings](shots/settings.png)

The big screen's own Settings page: **App order** (A-Z or recent first), the board's **Wi-Fi radio** and **Bluetooth
radio**, the **microSD card** mode, and the four **Quick actions**. Tap a card to step through its choices. The rest
of the settings are in the CYD Screen app and on jbweb (next section).

## Settings reference

The P4-specific settings, their defaults, and where to change them. **App** is the CYD Screen app on cp0, **Big** the
big screen's Settings page, **jbweb** the CYD page of the JumpBox web interface (all settings, grouped as below).

### Connection

| Setting | Choices (default first) | What it does | Where |
|---|---|---|---|
| Setup | **USB** for this board | cp0 powers the board and sends the picture over USB | App, jbweb |
| Wi-Fi network name / password | (empty) | The 2.4 GHz network the board joins (for the Wi-Fi fallback and Cast). The password is never shown again | App, jbweb |
| SD card | **Board**, cp0 drive, Off | Who has the microSD card: [microSD card](#microsd-card) | App, Big, jbweb |
| Wi-Fi radio | **On**, Off | The board's Wi-Fi. Off: no Wi-Fi fallback and no Cast | App, Big, jbweb |
| Bluetooth radio | **On**, Off | The board's Bluetooth, for the Bluetooth scan. Both radios off: the C6 is held in reset | App, Big, jbweb |
| Accept casts | **Off**, On | A PC or phone may start a cast to the board: [Accept casts](#accept-casts-let-a-pc-or-phone-start-the-cast) | Big (Tools > Cast), jbweb (Cast card) |

### Picture and display

| Setting | Choices (default first) | What it does |
|---|---|---|
| Mode | **Mirror**, Extend, Swap, Apps, Off | What the board shows (see [First start](#3-plug-it-in)) |
| Picture | **1:1**, Fill screen, Zoom, Full screen | How cp0's picture is scaled in Mirror |
| Layout | **Auto**, Big screen, Classic | Mode Apps' interface |
| CYD board | **Auto**, ..., ESP32-P4 4.3in | Which firmware to flash. Set **ESP32-P4 4.3in** for a board that doesn't answer yet |
| Key bar, Status line | **Shown**, Hidden | The touch key bar and the status line under the picture |

### Power

| Setting | Choices (default) | What it does |
|---|---|---|
| Brightness | 25-100% (**60%**) | The board's backlight, the most it gets. The backlight is its biggest load |
| On battery | 20-60% (**40%**) | The brightness cap while cp0 runs on its battery |
| Sleep after dark (plugged in) | Never, 30 s, **1 min**, 5 min, 15 min | The board sleeps once cp0's screen has been dark this long |
| Sleep on battery | Never, **30 s**, 1 min, 5 min, 15 min | The same while cp0 runs on battery |
| Battery low sleep | Off, <10%, **<15%**, <25% | On battery, below this level of **cp0's** battery, the board sleeps |
| Wake on touch | **On**, Off | A touch wakes the sleeping board, and cp0 with it |

The power settings are in the CYD Screen app (Power page) and on jbweb; the big screen doesn't show them.

## microSD card

The card slot can be in one of three modes (setting **SD card**):

| Mode | What happens |
|---|---|
| **Board** | The board keeps the card and reports it (size, filesystem, free space: Tools' title line, `cydscreen --sd-info`) |
| **cp0 drive** | The board hands the card to cp0 as a **USB drive** on the same cable (USB link only). The picture never drops |
| **Off** | The slot is released and the card unpowered: safe to take out or swap |

### Getting files off the card

1. Set **SD card** to **cp0 drive** (CYD Screen app, big-screen Settings, or jbweb).
2. Open jbweb's **Files** page: the card shows up with cp0's USB drives (mounted when you open it). Copy files to or
   from it in the browser or over WebDAV.
3. **Eject** it on the Files page (or unmount it on cp0) before you switch the mode back.

cydscreen **refuses** to leave "cp0 drive", and refuses a board firmware update, while cp0 still has the drive
mounted: the reason shows in the app and in `cydscreen` status. Unmount first; that keeps the card's filesystem safe.

### Card formats

| Format | Board mode | cp0 drive mode |
|---|---|---|
| FAT32 (and FAT16) | Yes | Yes |
| exFAT (most cards over 32 GB come this way) | **No** ("no FAT filesystem") | Yes, cp0 reads it |
| GPT-partitioned card | Yes (its FAT partition) | Yes |

Long file names work. To use a large card in Board mode, format it FAT32.

## Wi-Fi and Bluetooth

### Joining a network

The board's Wi-Fi (the C6, **2.4 GHz only**) joins the network you set in the CYD Screen app (**Connection** page,
Wi-Fi network name and password) or on jbweb's CYD page. cydscreen sends it over the cable once; the board keeps it.
Your home Wi-Fi works, and so does cp0's own hotspot.

### The USB to Wi-Fi to USB fallback

With **Setup: USB**, the **Wi-Fi radio** on and a network set, the board joins that network in the background. Then:

1. Pull the USB cable: the picture **carries on over Wi-Fi** (the board needs power from somewhere: a battery on CN4
   or another 5 V supply).
2. Plug it back in: the picture goes back to the **USB** link.

This also works after a restart with the cable out: cydscreen remembers the board and finds it again by its mDNS name
if its address changed. Wi-Fi is much slower than USB (TCP about 2-4 MB/s), so the picture uses JPEG there.

### Radios on and off

**Wi-Fi radio** and **Bluetooth radio** (CYD Screen app, big-screen Settings, jbweb). Switching off saves power and
keeps the board off the air. Wi-Fi off also means no Cast and no fallback.

### Bluetooth scan

![Bluetooth scan](shots/bluetooth.png)

Tools > **Bluetooth scan**: a 10 s Bluetooth LE scan by the board. The strongest 10 devices, with name, address,
signal and company ID. From cp0's terminal: `cydscreen --scan-ble [SECONDS]`. (The C6 does Bluetooth LE only, not
Bluetooth Classic.)

## Cast: your PC or phone on the board

Cast shows a computer's or phone's screen on the board over Wi-Fi. It uses **VNC**: you run a VNC server on the PC or
phone, and the board's firmware is the viewer. The board's touch is the mouse, and cp0's keyboard types on the PC.

**What you need:** the board on Wi-Fi (see above), and the PC or phone on the same network (or reachable from it).

### Set up the PC or phone

The board supports VNC's normal password (**up to 8 characters**) or no password. It doesn't support encrypted
logins (Apple's own, VeNCrypt, RA2).

**Windows: TightVNC Server**

1. Install TightVNC (the Server part is enough).
2. In its settings (**Server** tab): main server port **5900**, accept connections on, and set a **Primary password**
   of 8 characters or fewer (VNC uses only the first 8).
3. Let it through the Windows firewall when asked (private networks).

**macOS: Screen Sharing**

1. System Settings > General > **Sharing** > **Screen Sharing** on.
2. Click the (i) next to it, open **Computer Settings**, switch on **"VNC viewers may control screen with password"**
   and set a password of 8 characters or fewer.

**Linux: x11vnc or wayvnc**

- **x11vnc** (X11 desktops): `x11vnc -storepasswd` once, then `x11vnc -display :0 -rfbauth ~/.vnc/passwd -forever`.
- **wayvnc** (Wayland, for example Sway): its logins are encrypted ones, which the board can't do yet. It works only
  with authentication off, so use it only on a network you trust.
- Only VNC's own password works for now.

**Android: droidVNC-NG**

1. Install **droidVNC-NG** (F-Droid or Google Play) and grant what it asks (screen capture, accessibility for the
   touch input).
2. Set a password of 8 characters or fewer in its settings, then **Start**.
3. Switch **battery optimisation off** for droidVNC-NG (Android settings > Apps > droidVNC-NG > Battery >
   Unrestricted), or Android may stop it in the background.

### Start a cast

From the big screen: **Tools > Cast**.

![The Cast page](shots/cast-list.png)

1. The head line says which network the board is on and its address.
2. The list shows the VNC servers the board **found** on its network, then **saved** ones. Tap one to cast.
   A row that needs a password you haven't saved opens **Add** with its address filled in.
3. **Scan** looks again. **Add** types in a source. **Resume** reconnects to the last one, without retyping its
   password if the board kept it.
4. If the board's Wi-Fi is off, the button reads **Turn Wi-Fi on**. A cast never turns a radio on by itself.

**Add a source** is typed on the Cardputer:

![Add a source](shots/cast-add.png)

- **Host or address**, optionally `:display` or `:port` (for example `192.0.2.20`, `office-pc:1`,
  `192.0.2.20:5901`). Tab moves to the next field.
- **Password**, up to 8 characters, shown as dots. cp0 never stores or logs it.
- **Keep the password on the board**: saved on the board only, so Resume and the row work next time.
- **Enter** connects, **Esc** cancels.

From a browser: jbweb's **CYD page** has a **Cast** card that does the same (found and saved sources, host and
password, Resume last, Stop, Turn Wi-Fi on). The password is sent once and never shown again.

### While casting

The PC's screen fills the board, scaled to fit with its shape kept. Desktops up to 2560x1600 work.

| On the board | On the PC |
|---|---|
| Tap | Left click |
| Touch and hold | Right click |
| Two-finger drag | Scroll |

cp0's keyboard types on the PC. **Fn+Del** sends **Ctrl+Alt+Del**.

**To stop a cast**, any of these:

- **Hold the board's top-left corner for 2 s** (a shorter press there is a normal click).
- **Ctrl+Alt+Backspace** on cp0.
- **Stop** on jbweb's Cast card.
- Closing the VNC server on the PC.

The board then gives the screen back to cp0. If cp0's link drops during a cast, the cast carries on. If the Wi-Fi or
the PC drops, the board retries the same source for about a minute.

### What to expect

| Link | Speed |
|---|---|
| PC or phone on the same Wi-Fi as the board | A desktop updates smoothly; text is sharp, small text gets small at 800x480 |
| Over the internet or a relay (a VPN through cp0, for example) | A few frames per second (about 5 measured) |

Video plays but isn't smooth. While a cast is on, the board turns Wi-Fi power saving off, cp0 doesn't let the board
idle-sleep, and the backlight stays at your Brightness setting.

## Accept casts: let a PC or phone start the cast

Normally the board connects to the PC. With **Accept casts** on, the PC or phone connects to the board instead (VNC's
"reverse connection"). Handy for a phone, whose address changes.

![Accept casts on the Cast page](shots/cast-accept.png)

### Turn it on

- Big screen: **Tools > Cast**, the **Accept casts from PCs and phones** switch.
- jbweb: the switch on the CYD page's **Cast** card.

It is **off by default**. While it is on, and the board's Wi-Fi is up and no cast is running, the board listens on
**TCP port 5500**. Off: nothing listens.

### Cast from the PC or phone

- **droidVNC-NG:** start the server, then use its reverse connection option: enter the board's address (shown on the
  Cast page) and port **5500**.
- **TightVNC Server (Windows):** right-click its tray icon > **Attach Listening Viewer...** and enter the board's
  address (port 5500 is the default).
- **x11vnc:** `x11vnc -display :0 -rfbauth ~/.vnc/passwd -connect BOARD_ADDRESS:5500`

### Approve it on the board

A device that isn't allowed yet gets a prompt on the board:

![The board's approve prompt](shots/board-approve.png)

- **Deny**, **Allow this time**, or **Always allow**. No answer in 20 s denies it.
- jbweb's Cast card shows the same question with the same three answers.

If the PC or phone asks for its VNC password (droidVNC-NG always does, even on a reverse connection), the prompt asks
for it:

![The password prompt](shots/board-password.png)

- Type the password on the Cardputer (shown masked): **Enter** allows, **Esc** denies. You can't allow without a
  password. No answer in 60 s denies it.
- **Save** (with Always allow) keeps the password on the board for that device.
- A saved password is only used for a device you allowed always, and only when it comes from the same network
  adapter (MAC address) it was saved from. Through a relay (for example cp0's hotspot), nothing is saved: the prompt
  says "Relayed connection: not saved", and you type it each time. A phone with a randomised MAC also asks each time.

### Allowed devices

![Allowed devices](shots/cast-allowed.png)

**Always allow** remembers the device by its address and desktop name (up to 8; the oldest drops off), and its next
cast starts at once. Forget one or all on the big screen (**Allowed devices** on the Cast page) or on jbweb.

### Security notes

- Remembering a device is a **convenience, not proof of who it is**: anything on your network can use the same
  address and name. Leave Accept casts off when you don't need it, especially on shared networks.
- One pending connection at a time; a connection must start within 10 s; a refused address is shut out for a while;
  each accept and deny is logged (address only).
- While a cast is on, new incoming connections are refused.
- VNC itself isn't encrypted. Use it on networks you trust, or over a VPN.

## Power and sleep

| Situation | What the board does |
|---|---|
| No cp0 for 60 s | Dims to about 10%, CPU slowed down |
| cp0's screen dark for **Sleep after dark** (or **Sleep on battery**) | Sleeps: panel, backlight and radio off. A touch (Wake on touch), the screen coming on, or a packet wakes it |
| Idle sleep with **Accept casts** on | Screen off only: Wi-Fi and the listener stay up, and a cast coming in wakes the board and cp0 |
| cp0's battery below **Battery low sleep** (15%) | Sleeps fully (Wi-Fi too) and ends any cast. This always wins |
| A cast is on | No idle sleep |

**cp0's own clean shutdown:** jbweb's **Power** page shuts cp0 down cleanly when its battery reaches the shut-down
level (3%), instead of a brown-out. The board, on cp0's power, goes dark with it.

## Updating and recovery

### Updating from cp0

A new cydscreen package carries the matching board firmware. Install the package, then:

- **CYD Screen app > Tools > Firmware**. The board updates over the cable and restarts.
- Or from cp0's terminal:

  ```sh
  systemctl --user stop cydscreen
  cydscreen --update-firmware          # the bundled firmware
  # or: cydscreen --ota /path/to/firmware.bin
  systemctl --user start cydscreen
  ```

An update is refused on battery (plug in cp0's charger; `--force` overrides), over Wi-Fi, and while cp0 has the
microSD drive mounted.

### Automatic rollback

Since firmware **1.2.3** the board's bootloader can roll back: a new firmware has to reach cydscreen once (its first
link) to be kept. If it crashes or restarts before that, the board boots the previous firmware again.

Rollback lives in the **bootloader**, and an update over the cable only replaces the app. So a board gets rollback
only after **one full flash over the full-speed port** with a 1.2.3 or later build (the command in
[First start](#2-flash-the-board-once-a-new-board)). A board flashed that way once has it from then on.

### A stuck board

1. **Power it off completely and on again** (unplug every cable and the battery, or press the power button SW3).
   Most hangs after an update clear this way.
2. Still stuck: plug the **full-speed** port into a PC or cp0 and do the **full flash** from
   [First start](#2-flash-the-board-once-a-new-board) with **esptool 5.x** (never cp0's apt esptool 4.7). Hold BOOT,
   tap RESET, let go of BOOT if it won't connect. Your Wi-Fi network, allowed devices and saved sources are kept.

### The board's log

- **Live**: the full-speed port is a serial console at **115200** baud (any serial monitor, or
  `python -m serial.tools.miniterm COM5 115200`). Tap RESET to see the boot.
- **Kept**: the board also keeps its own log, which survives a restart and records why it restarted. It can be read
  over the main link (protocol `LOG_FETCH`); there is no button for it in the app yet.

## Pinout and I/O

![JC4880P443 pinout](../pinout.svg)

The **[I/O reference](../io-reference.html)** is an interactive page: a drawing of the back of the board with every
connector, and the JP1 header where you tap a pin to see what it is and what is safe to do with it. GitHub shows its
source, so download it (or clone the repository) and open it in a browser.

The pins come from Guition's schematic and community notes; check against the silkscreen and a meter before wiring
anything. **3.3 V logic only, nothing is 5 V tolerant.**

### JP1 header (2x13, 2.54 mm, pin 1 square)

| Pin | Signal | | Pin | Signal |
|---|---|---|---|---|
| 1 | 3V3 | | 2 | 5V |
| 3 | 3V3 | | 4 | 5V |
| 5 | GND | | 6 | GND |
| 7 | GPIO52 (analog ADC2 ch3) | | 8 | GPIO33 |
| 9 | GPIO51 (analog ADC2 ch2) | | 10 | GPIO31 |
| 11 | GPIO50 (analog ADC2 ch1) | | 12 | GPIO30 |
| 13 | GPIO49 (analog ADC2 ch0) | | 14 | GPIO29 |
| 15 | GPIO35 BOOT strap: **don't use** | | 16 | GND |
| 17 | GPIO34 | | 18 | 3V3 |
| 19 | GPIO32 | | 20 | C6 U0RXD (radio flashing only) |
| 21 | GPIO28 | | 22 | C6 U0TXD (radio flashing only) |
| 23 | SDA (GPIO7, shared with touch and codec) | | 24 | C6 IO9 (radio flashing only) |
| 25 | SCL (GPIO8, shared) | | 26 | C6 CHIP_PU (radio reset) |

**11 free GPIO**: 28, 29, 30, 31, 32, 33, 34, 49, 50, 51, 52. Each drives only a few mA: use a transistor or relay board
for anything bigger than an LED. Add-on I2C devices must avoid the touch chip's and codec's addresses (0x5D, 0x14,
0x18).

### Connectors

| Connector | What | Pins |
|---|---|---|
| JP1 | Expansion header, 2x13 | Above |
| CN2 | Power + UART0, MX1.25 4-pin | 1 VIN (5 V in), 2 TXD GPIO37, 3 RXD GPIO38, 4 GND |
| J5 | UART1 (TTL), 4-pin | 1 USB 5 V, 2 TX1 GPIO26, 3 RX1 GPIO27, 4 GND |
| J4 | RS485 (MAX485), 4-pin | 1 USB 5 V, 2 A, 3 B, 4 GND. Powered from USB 5 V only: not on battery alone |
| CN3 | I2C, 4-pin | 1 GND, 2 3V3, 3 SCL GPIO8, 4 SDA GPIO7 |
| CN4 | Battery (IP5306) | 1 BAT+, 2 BAT− |
| CN1 | Speaker (amp enable GPIO11) | 1 SPK+, 2 SPK− |
| microSD | 4-bit SDMMC | CLK 43, CMD 44, D0-D3 39-42 |
| Camera | MIPI-CSI | Control at 0x36 on the I2C bus |
| USB-C x 2 | High speed (cp0 link), full speed (flash, log) | See [Connecting it](#connecting-it) |
| Buttons | BOOT (GPIO35), SW2 reset, SW3 power | |

### Planned

These are **planned, not built yet**:

- A **GPIO dashboard**: live pin levels, outputs, PWM and the analog inputs on the big screen and jbweb.
- A **serial console** viewer for UART0, UART1 and RS485, typed on the Cardputer.
- An **RS485 / Modbus** sniffer with a live table of decoded frames.

## Troubleshooting

| Symptom | Likely cause | What to do |
|---|---|---|
| Screen stays at "Waiting for the CardputerZero..." | Cable in the **full-speed** port, a charge-only cable, cp0's USB switch not on HUB, or cydscreen not running | Use the **high-speed** port and a data cable; switch cp0 to HUB; check `systemctl --user status cydscreen` |
| Nothing at all, board dark | USB-C to USB-C cable without a 5.1 kΩ CC resistor on the board's side | Use a USB-A to USB-C cable, or add the resistor ([The cable](#the-cable)) |
| Picture works but slowly | The board's fast USB link isn't open to cydscreen | The user running cydscreen must be in group `plugdev` (pi is by default); log in again after the install |
| Brown-outs, cp0 restarts at full brightness | Power budget | Lower Brightness, fit a battery, or power the board separately ([Power budget](#power-budget)) |
| Board restarts over and over after an update | A firmware that fails before its first link | Power-cycle; it rolls back if the bootloader has rollback; else the full flash ([A stuck board](#a-stuck-board)) |
| Wi-Fi doesn't join | A 5 GHz network (the C6 is 2.4 GHz only), wrong password, Wi-Fi radio off | Use a 2.4 GHz network; set it again in the CYD Screen app; Wi-Fi radio On. After 5 failed tries the board waits 30 s before trying again |
| Cast: "The board's Wi-Fi is off" / "hasn't joined its Wi-Fi network yet" / "has no Wi-Fi network set" | As it says | Turn Wi-Fi on (button on the Cast page), wait for the join, or set a network |
| Cast: "Wrong password" or "This source needs its password" | Password missing or wrong. VNC uses only the first 8 characters | Add the source again with the password; on the PC, set a password of 8 characters or fewer |
| Cast: "This server's login isn't supported (VNC password only)" | macOS without the VNC password option, or an encrypted login (wayvnc, RealVNC's default) | macOS: switch on "VNC viewers may control screen with password". Others: choose VNC password authentication |
| Cast: "Not a VNC server" | The address and port answer, but not with VNC (wrong port, or an RDP port) | Check the port (5900 is display 0; `:1` is 5901) |
| Cast: "Can't reach ..." | Wrong address, PC asleep, or a firewall | Check the address; allow the VNC server through the PC's firewall |
| Cast: "Not enough memory..." or "Desktop ... is too big" | The board's memory is short, or the desktop is over 2560x1600 | Lower the PC's resolution; restart the board if it says memory |
| Cast is slow, or picture quality drops part-way | The board's JPEG decoder refused a picture, so JPEG is off for the rest of that cast | Stop and start the cast to get JPEG back. Expect a few fps over the internet |
| An incoming cast never shows a prompt | Accept casts off, the board's Wi-Fi down, a cast already on, or the PC aiming at the wrong port | Switch Accept casts on; aim at the board's address, port **5500** |
| microSD: "no FAT filesystem" | The card is exFAT (or unformatted) | Format it FAT32 for Board mode, or use cp0 drive mode |
| Can't switch SD card back from cp0 drive, or update refused | cp0 still has the drive mounted | Eject it on jbweb's Files page (or unmount it), then switch |

## Features and versions

**What works today:**

- Second screen for cp0 over USB 2.0 High Speed: mirror, extend, swap, and the big-screen interface (Home, Apps,
  Net, Tools, Settings) at 800x480, about 28-30 fps for full frames.
- Touch, touch keys, cp0's keyboard; brightness, dimming and sleep like the CYD; low-battery sleep.
- Wi-Fi fallback (USB to Wi-Fi to USB); Wi-Fi and Bluetooth radio switches; Wi-Fi scan; Bluetooth LE scan.
- microSD: board, cp0 drive (USB mass storage on the same cable) or off; FAT32, long names, GPT cards.
- Cast (VNC viewer in the board's firmware): found, saved and typed-in sources, Resume last, touch as mouse, keys,
  Ctrl+Alt+Del. Accept casts with an approve prompt, password prompt and remembered devices.
- Firmware updates over the cable from cp0, with automatic rollback (bootloader from 1.2.3 on).

**Versions this guide describes:**

| Part | Version |
|---|---|
| P4 board firmware | **1.2.4** (bundled with cydscreen) |
| cydscreen (CYD Screen app and service, on cp0) | **0.27.0** |
| jbweb (the web interface, CYD page and Cast card) | **0.16.0** |

**More detail:** [apps/cydscreen/README.md](../../../apps/cydscreen/README.md) (the service, settings, control socket),
[firmware/README.md](../firmware/README.md) (building the firmware, protocol features),
[README.md](../README.md) (the board's hardware notes).

The screenshots are drawn by the real interface code with sample data; the board's prompts come from the firmware's
own drawing code.
