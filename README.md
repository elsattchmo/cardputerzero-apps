# CardputerZero apps: a second screen, a terminal and a pocket JumpBox

Apps for the **M5Stack CardputerZero** ("cp0"), a pocket Linux computer with a keyboard and a 320x170 screen.
Plug in a cheap touch screen and the CardputerZero gets a **second screen** with touch keys, an app grid and a
dashboard. Add a 4.3" ESP32-P4 board and it becomes a **big-screen cockpit** that can also show your PC or
phone. And JumpBox turns the CardputerZero into a **Wi-Fi hotspot that reaches the VLANs** on its Ethernet
port, with a web hub for your phone.

<table>
<tr>
<td width="50%"><img src="apps/cydscreen/docs/shots/p4-home.png" alt="The P4 big screen: Home"></td>
<td width="50%"><img src="apps/cydscreen/docs/shots/p4-cast.png" alt="The P4 big screen: Cast"></td>
</tr>
<tr>
<td align="center"><b>P4 big screen</b>: Home, with connections, live graphs and quick actions</td>
<td align="center"><b>Cast</b>: show a PC or phone on the big screen, or let one cast to it</td>
</tr>
<tr>
<td><img src="apps/cydscreen/docs/shots/cyd-home.png" alt="The CYD: Home"></td>
<td><img src="apps/jumpbox/docs/shots/connections.png" alt="JumpBox: Connections"></td>
</tr>
<tr>
<td align="center"><b>CYD</b> (320x240): Home, in Apps mode</td>
<td align="center"><b>JumpBox</b> on the CardputerZero: Connections</td>
</tr>
</table>

## Apps

| App | What it is | Version |
|---|---|---|
| [CYD Screen](apps/cydscreen/README.md) | A second screen for the CardputerZero: mirror its screen, swap apps onto the second screen, or use it as a touch desktop with an app grid and Home. Works with the classic CYD and the P4 big screen | 0.27.0 |
| [Terminal](apps/terminal/README.md) | A terminal (your shell, or `python3`) for the CardputerZero and its CYD, with scrollback and a full-screen layout on the CYD | 0.1.1 |
| [JumpBox](apps/jumpbox/README.md) | A Wi-Fi hotspot that routes its clients into VLANs on the Ethernet port, with a firewall, Tailscale and a screen app | 0.9.1 |
| [jbweb](apps/jbweb/README.md) | JumpBox's phone-friendly web hub: status, the CYD's controls, the screen, a shell, files, app updates and more | 0.16.0 |

## Two screens

CYD Screen drives two kinds of board. Both get their firmware from the CYD Screen package, and both are set up
from the same places.

| | **Classic CYD** | **P4 big screen** |
|---|---|---|
| Board | "Cheap Yellow Display", ESP32-2432S028 | GUITION JC4880P443, ESP32-P4 with an ESP32-C6 radio |
| Screen | 2.8", 320x240, resistive touch | 4.3", 800x480, capacitive touch |
| What you need | The board and a USB cable (A-to-micro or A-to-C), or a Grove cable | The board and a USB-C **data** cable to its high-speed port. A LiPo on its battery connector is recommended |
| How it connects | Grove UART (1.5 to 2.5 Mbaud, the fastest for it) or USB serial (about 50 KB/s); Wi-Fi when the cable is out and it has its own power | USB high-speed bulk: about 28 full 800x480 frames a second, raw; Wi-Fi when the cable is out |
| Picture | The CardputerZero's 320x170 screen at 1:1, or stretched | The CardputerZero's screen scaled up, or the big-screen UI drawn natively at 800x480 |
| What it can do | Mirror, Extend, Swap and Apps mode; touch keys; Home and the app grid; Wi-Fi scan and a listen-only Wi-Fi monitor; video test | All the modes, plus the big-screen cockpit (Home, Apps, Net, Tools, Settings), Cast (VNC) and Accept casts, Wi-Fi and Bluetooth scans, its microSD card as a cp0 USB drive, radio switches, sleep at low battery |
| Power | Powered by the CardputerZero (Grove 5V or USB), or by its own charger | About 1.6 W from USB; its IP5306 charger keeps a LiPo topped up, so it survives the cable being pulled |
| Guide | [apps/cydscreen/README.md](apps/cydscreen/README.md) | [hardware/jc4880p443/docs/GUIDE.md](hardware/jc4880p443/docs/GUIDE.md) |

## Highlights

**CYD Screen**

- **Mirror, Extend, Swap or Apps.** Mirror cp0's screen, give the second screen its own apps, swap the app and the Menu
  between the screens, or turn it into a touch desktop with **Home** (gauges, graphs, quick actions) and an **app grid**
  (pin apps, sort A-Z or by recent).
- **Big-screen cockpit** on the P4: a rail with Home, Apps, Net, Tools and Settings, drawn natively at 800x480.
- **Cast** your PC or phone onto the big screen over Wi-Fi (any VNC server; the board finds them over mDNS). The screen's
  touch is the mouse and the CardputerZero's keys are forwarded.
- **Accept casts**: let a PC or phone start the cast (VNC reverse connection, port 5500). A new device gets an approve
  prompt on the board: Deny, Allow this time, or Always allow.
- **The P4's microSD card as a cp0 drive** over the same USB cable, or kept by the board, or switched off to swap it.
- **Radios**: switch the P4's Wi-Fi and Bluetooth on or off; scan Wi-Fi networks and Bluetooth LE devices.
- **Wi-Fi fallback**: pull the cable and the picture goes on over Wi-Fi, then back to the cable when it is plugged in.
- **Sleep and low-battery protection**: the second screen sleeps with cp0's screen, sleeps sooner on battery, and goes
  to sleep below a battery level you pick. A touch wakes both.
- **Firmware updates** for both boards come with the package and go over the cable.

**Terminal**: a VT terminal on cp0 or the CYD, with Shift+Up/Down scrollback, font sizes, and 53x30 characters
on the CYD in full screen.

**JumpBox and jbweb**

- A WPA2 hotspot with a QR code, VLAN profiles on the Ethernet port, internet and Tailscale through the uplink, and an
  always-on firewall for cp0 itself.
- jbweb on your phone: cp0's screen, a shell, files, the camera, device health, the CYD page (settings, Cast card,
  Bluetooth scan, video test) and more.
- **Clean shutdown at 3 %**: on battery, jbweb powers cp0 off at the critical level (2, 3 or 5 %, default 3) instead
  of letting it brown out.
- **App updates from jbweb**: Maintenance > Updates finds newer releases of the installed apps here and installs them,
  checking each deb against the release's `SHA256SUMS`.

Planned, not built yet: a GPIO dashboard, a serial console, RS485 and Modbus tools on the P4 board, RDP, and SDR.

## Install

Download the .deb files from this repo's **Releases** page. Current versions: cydscreen 0.27.0, terminal 0.1.1,
jumpbox 0.9.1, jbweb 0.16.0. On the CardputerZero run:

```sh
sudo apt install ./cydscreen_0.27.0_arm64.deb ./terminal_0.1.1_arm64.deb
sudo apt install ./jumpbox_0.9.1_arm64.deb ./jbweb_0.16.0_all.deb
```

Install only what you want; the apps' READMEs say what each package does and what it needs first. After the first
cydscreen install, log out and in again (or reboot) so you get its new group.

Every release also carries a `SHA256SUMS` file. To check a download, put it next to the debs and run
`sha256sum --ignore-missing -c SHA256SUMS`. jbweb's Maintenance page uses the same file: it finds newer releases of
the installed apps here and installs a deb only when its checksum matches.

## Quick start

**Classic CYD**

1. Plug the CYD into the CardputerZero's USB-A port (USB switch on **HUB**), or wire it to the Grove port.
2. Open **CYD Screen** from the CardputerZero's menu. On the **Conn** page set **CYD board** to your board, then on
   the **Tools** page use the **Firmware** row to flash it (a new CYD needs `sudo apt install esptool` once).
3. The CYD shows cp0's screen with six touch keys under it. On the **Pic** page, **Mode: Apps** gives you Home and
   the app grid.

**P4 big screen**

1. For the first flash, plug the board's **full-speed** USB-C (the USB-Serial/JTAG one) into the CardputerZero. In
   CYD Screen set **CYD board** to **ESP32-P4 4.3in** and use **Tools > Firmware** (needs `sudo apt install esptool` once).
2. Then move the cable to the board's **high-speed** USB-C. The picture runs over USB bulk; later firmware updates go
   over this cable.
3. Set **Mode: Apps** for the big-screen cockpit (Layout **Auto** picks it on an 800x480 screen). For Cast, give the
   board a Wi-Fi network and open **Tools > Cast**.

The full walk-through, with pictures: [hardware/jc4880p443/docs/GUIDE.md](hardware/jc4880p443/docs/GUIDE.md).

## Guides

| Guide | What is in it |
|---|---|
| [hardware/jc4880p443/docs/GUIDE.md](hardware/jc4880p443/docs/GUIDE.md) | The P4 big screen: setting it up, the cockpit, Cast, the SD card, the radios |
| [apps/jumpbox/docs/GUIDE.md](apps/jumpbox/docs/GUIDE.md) | What you can do over each connection (hotspot, phone, Tailscale, USB, the CYD), with screenshots |
| [apps/cydscreen/README.md](apps/cydscreen/README.md) | CYD Screen: modes, every setting, the control socket, firmware |
| [apps/jbweb/README.md](apps/jbweb/README.md) | jbweb's pages, Maintenance and updates, security |
| [apps/terminal/README.md](apps/terminal/README.md) | Terminal: keys and sizes |
| [hardware/cp0-cyd-enclosure/README.md](hardware/cp0-cyd-enclosure/README.md) | A 3D-printable case for a CardputerZero and a CYD |

## Build and test

Needs, on Debian, Ubuntu or WSL: `sudo apt install gcc make python3 python3-numpy python3-pil python3-cairo
fonts-dejavu-core cmake libsdl2-dev nodejs` (plus `dpkg-deb`, already there on Debian and Ubuntu, only for the package
tests). Without numpy, Pillow or pycairo some tests skip. jbweb needs Python 3.11 or later and Node.js 18 or later.

On Linux or WSL, from the repo root:

```sh
make -C apps/cydscreen/app
make -C apps/cydscreen/screens all test
make -C apps/terminal all test
(cd apps/cydscreen && python3 -m unittest discover -s tests)
cmake -S apps/jumpbox -B build/jb -DJB_BACKEND=sdl && cmake --build build/jb -j
ctest --test-dir build/jb --output-on-failure
(cd apps/jbweb && python3 -m unittest discover -s tests -t .)
(cd apps/jbweb && node --test tests/*.mjs)
```

Building the packages is in each app's README (Build from source). The board firmware ships prebuilt inside the
cydscreen package. To publish your own builds as a release, write their checksums with
`bash tools/release/make-sums.sh <dir-with-the-debs>` and attach the `SHA256SUMS` it makes next to the debs
(`bash tools/release/test_make_sums.sh` tests it).

## Layout

| Path | What is there |
|---|---|
| `apps/cydscreen/` | CYD Screen: the CardputerZero app, the host service, the CYD firmware, the virtual-screen module |
| `apps/terminal/` | Terminal |
| `apps/jumpbox/` | JumpBox: the service (`jumpboxd`), the screen app, the firewall guard |
| `apps/jbweb/` | jbweb, JumpBox's web hub |
| `apps/linkprobe/`, `apps/lanprobe/` | The shared parts only: drawing, screen and keyboard code, link and ping code, and the VLAN profile and network control code JumpBox builds from. They come from the LinkProbe and LanProbe apps, which are not part of this repo |
| `tools/device/` | Windows helpers to find and reach the CardputerZero (`cz.ps1`), and `cp0-tune.sh`, which jbweb's package carries |
| `tools/release/` | `make-sums.sh`, which writes the `SHA256SUMS` file a release carries |
| `hardware/cp0-cyd-enclosure/` | A 3D-printable case, below |

## Enclosure

A hinged case that holds a CardputerZero and a CYD, as STL files and one STEP file:
[hardware/cp0-cyd-enclosure/README.md](hardware/cp0-cyd-enclosure/README.md). It is licensed CC BY-NC 4.0.

## License

- **Our code** (the apps, firmware, tools): the **PolyForm Noncommercial License 1.0.0**. You may use, change and share it
  for any noncommercial purpose, free of charge. You may not sell it, and you must keep the credit line (elsattchmo).
  The text is in [LICENSE](LICENSE).
- **The CYD firmware** has an exception for the LGPL 2.1 parts of the Arduino core it links; [LICENSE](LICENSE) describes it.
- **The virtual-screen kernel module** (`apps/cydscreen/screens/kmod`, `cpzvfb`): **GPL-2.0-only**.
- **The enclosure files**: **Creative Commons Attribution-NonCommercial 4.0** (CC BY-NC 4.0).
- **Third-party parts** (the CYD firmware's libraries, the terminal's font, and others) keep their own licences, listed in
  each app's `packaging/copyright`.
