# jbweb user guide

jbweb is the CardputerZero's web hub: open it in a phone or laptop browser and you get the JumpBox controls, a live
drawing of the device, a shell, the screen mirror, files, the camera, the intercom, the CYD or P4 second screen and
more. This guide is for **jbweb 0.16.0** with **JumpBox 0.9.1** and **CYD Screen 0.27.0**. Install steps and every
detail are in the [jbweb README](../README.md); what each connection to cp0 can do is in the
[JumpBox guide](../../jumpbox/docs/GUIDE.md).

"cp0" means the CardputerZero. The screenshots use made-up sample data.

<table>
<tr>
<td><img src="./shots/home.png" width="260" alt="Home: Connections card and the drawing of cp0"></td>
<td><img src="./shots/cyd-cast.png" width="260" alt="CYD screen page: the Cast card while casting"></td>
<td><img src="./shots/power.png" width="260" alt="Power page: Critical battery"></td>
</tr>
<tr><td>Home</td><td>Cast a PC to the P4 screen</td><td>Critical battery shutdown</td></tr>
</table>

## Contents

- [What's new since 0.10.0](#whats-new-since-0100)
- [Features](#features)
- [Getting in](#getting-in)
- [Finding your way around](#finding-your-way-around)
- [Home](#home)
- [JumpBox page](#jumpbox-page)
- [Set up (the Connect wizard)](#set-up-the-connect-wizard)
- [Tailscale](#tailscale)
- [CYD screen page](#cyd-screen-page)
- [Files](#files)
- [Power](#power)
- [Maintenance and updates](#maintenance-and-updates)
- [Other pages](#other-pages)
- [Taking these screenshots](#taking-these-screenshots)

## What's new since 0.10.0

0.10.0 was the last public release. Since then:

- **Tailscale page** (0.11.0): log in by scanning a QR code, switch Tailscale on and off, pick an exit node, offer cp0
  as one, Accept routes, Accept DNS, **Serve jbweb** (no typing `tailscale serve`), peers with Ping, VLANs over
  Tailscale.
- **Connect wizard** (0.12.0): More > Set up. Scan the Cardputer's QR code to sign in with no typing, then one card per
  step: password, Bluetooth, Wi-Fi and your phone's hotspot, Tailscale, uplink order, auto-find, and a summary that
  tests each link. A refused Bluetooth pairing is explained in plain words.
- **Phone links** (0.12.1 to 0.12.3): jbweb also answers on cp0's address on your phone's Bluetooth tethering or
  hotspot, and Home shows a Phone tile with the address to open.
- **Home** (0.12.5 to 0.15.0): a **Connections** card first (In and Out lines and six tiles, in the same words as the
  Cardputer's screen), Settings shortcuts, a **CYD card**, and the linked CYD drawn above cp0 with a line to the port
  it is on.
- **Radios and preferred links** (0.14.0, 0.15.0): the JumpBox page has a **Screen tabs** editor for the Cardputer's
  screen app, a **Wi-Fi radio** switch and a **preferred Wi-Fi order** with per-network Auto-join; the Bluetooth page
  has a **Bluetooth radio** switch and **preferred phones**. **Log out** is in the Settings menu.
- **CYD screen page and the P4 board** (0.15.1, 0.16.0): on a board with its own radios (the ESP32-P4 4.3 inch
  board), Wi-Fi radio and Bluetooth radio switches, a **Bluetooth scan** card and a **Cast** card: show a PC or phone
  on the board over VNC, or switch on **Accept casts** and approve each device (with its VNC password when it asks for
  one). The board's **SD card** setting (Board, cp0 drive, Off) is on the same page.
- **Critical battery** (0.15.2): on the Power page, on by default. On battery at or below 3 % (or 2 or 5 %) for 2
  minutes, jbweb shuts cp0 down cleanly instead of letting a flat battery brown out in a reboot loop.
- **Files** shows the P4 board's microSD card as a USB drive while its SD card setting is **cp0 drive**.

The full list is under Versions in the [README](../README.md).

## Features

| Area | What you get |
|---|---|
| Connections | Home's Connections card and live drawing of cp0: how *you* reach it, every port, the CYD's link |
| JumpBox | Hotspot on, hotspot only or off; VLAN profiles; join QR code; cp0's Wi-Fi with a preferred order; Screen tabs |
| Set up | The Connect wizard, signed in from the Cardputer's QR code |
| Tailscale | Login by QR code, exit node, Serve jbweb, peers, VLANs over Tailscale |
| CYD screen | Status and firmware, every CYD Screen setting, Apps mode screens, Wi-Fi scan, Bluetooth scan (P4), Cast (P4), listen-only Wi-Fi monitor, benchmark, video test |
| Remote control | Web shell, the screen mirror with remote keys (cp0's screen or the CYD's) |
| OnSite | Camera (snapshot, live view, timelapse, motion alerts), listen-in and a two-way intercom |
| Files | Pi's home, camera photos, logs and USB drives in the browser and over WebDAV |
| Serial, USB/IP | Serial consoles (USB adapters, the Grove UART); share a USB device with a PC |
| Bluetooth | A network and a serial console over Bluetooth, pairing by code, preferred phones, a BLE explorer |
| Tools | Network tools, Reach (ping and trace), radio links over SNMP, the Cap CC1101 sub-GHz tools, backup server |
| Device | Health and GPS, Power (battery saver, critical battery, modules), schedules, alerts with ntfy, job log, System, Firewall |
| Maintenance | Web password, backup and restore, app updates from GitHub Releases checked against `SHA256SUMS` |

Optional add-on modules come as a separate private package; their pages are marked **Private**. Nothing in this guide
needs one.

## Getting in

1. Put JumpBox and jbweb on cp0 ([README: Install](../README.md#install)).
2. On a new cp0 the Cardputer's screen opens **Set up** by itself. Scan QR 1 with your phone to join the JumpBox
   hotspot, then QR 2 to open jbweb already signed in. Follow the cards (see [Set up](#set-up-the-connect-wizard)).
3. Or by hand: set the web password on cp0 (JumpBox app, **Settings > Web password**), turn the hotspot on, join it
   from the phone and open `http://10.77.0.1:8780`.
4. For the intercom microphone and H.264 live video, use the secure page `https://10.77.0.1:8443` (the first visit
   shows a certificate warning; the README explains how to trust this JumpBox once).
5. From anywhere on your tailnet: switch on **Serve jbweb** on the Tailscale page, then open
   `https://<device>.<tailnet>.ts.net/`.

## Finding your way around

- **The bottom bar** (a side bar on a wide screen) has **Home**, up to three tabs you pick (OnSite and Links unless you
  change them) and **More**. Gear > **Tabs** chooses the three from OnSite, Links, JumpBox, CYD screen, Screen,
  Shell, Files, Tailscale and Bluetooth (pages of modules that are off are left out).
- **More** lists every page, grouped (Field & Remote, Jobs & Alerts, Device), and under All tools every module that is on.
- **The gear** on Home opens Settings: Appearance & Theme (five themes, accent colour, density), Hotspot settings,
  Tabs, Power and modules, Alerts, Maintenance, System and **Log out**.
- **The header** shows how you are connected ("via hotspot", "via Tailscale"), the firewall shield (green protected,
  amber something open for a while, red no guard) and the battery.
- Every button that asks cp0 something shows a spinner until the answer, then a short confirmation or the error under it.

<img src="./shots/more.png" width="300" alt="More: every page, grouped">

## Home

![Home on a laptop](./shots/home-desktop.png)

**Connections** is first: an **In** line (the live ways in), an **Out** line (where cp0's internet comes from and
whether it answers) and six tiles: Wi-Fi, Ethernet, Tailscale, Phone, USB and Hotspot. Tap a tile for its page.
**Turn hotspot on/off** and **Open JumpBox** sit beside it; turning the hotspot off while phones are on it asks first.

Below it, the **drawing of cp0** has two layers:

- **Connectivity**: how this browser reaches cp0 (your address, cp0's address on that link, the round trip and what
  the firewall lets in there), with a line from "You" to the port. RJ45, USB-A, HDMI, USB-C, Wi-Fi, Bluetooth and the
  battery are around it. A linked CYD or P4 board is drawn above cp0 with its link (Grove, USB or dashed Wi-Fi).
- **I/O & Buses**: Grove, the audio jack, the camera, I2C, the USB hub, the SD card and the EXT 14-pin Cap header.

Tap any port, tile or pin for the **inspector**: its details and actions, such as Open console for a USB-serial
adapter, Share over USB/IP, Open files and Eject for a USB drive, Scan I2C on Grove, or Replug.

<table>
<tr>
<td><img src="./shots/home-connectivity.png" width="300" alt="Home: Connectivity layer"></td>
<td><img src="./shots/home-io.png" width="300" alt="Home: I/O and Buses layer"></td>
</tr>
</table>

Further down: the **CYD card** while a CYD or P4 board is linked (link and speed, what it shows, power, touch,
uptime, resets), **Updates available** when Maintenance has something to install, **Live right now** (an open shell,
screen mirror, live camera or call; nothing streams until you start it), **Quick Launch** tiles (Customize picks them)
and the last log lines.

## JumpBox page

More > **JumpBox & Reach**.

<img src="./shots/jumpbox-page.png" width="300" alt="JumpBox page">

- **On / Hotspot only / Off**: On is the hotspot plus internet for its clients; Hotspot only gives no internet to clients.
- **Tiles**: the hotspot name and channel, clients, cp0's Wi-Fi and Tailscale.
- **cp0's Wi-Fi**: the **Wi-Fi** radio switch, the network cp0 is on, and **Preferred networks**: move a network up or
  down, untick its **Auto-join**, Connect, pick a **via** network, or Forget it. With **Auto-join preferred networks**
  on, cp0 switches to a higher network when it is in range, but never while the link is in use. **Add a network**
  scans and asks for a password. Turning Wi-Fi off while you are connected over it warns you first.
- **Clients**, **VLAN profiles** (turn on and off, delete) and **Add profile**.
- **Reach**: ping or trace an address through the uplink or a profile.
- **Join by QR**: the code phones scan to join the hotspot.
- **Screen tabs**: which tabs the Cardputer's screen app shows and their order. Connections stays first and Settings is
  always shown. **Save tabs** applies it on the screen at once.
- The sliders button opens the hotspot settings: name, password, subnet, internet for clients, idle off, start on boot,
  VLANs over Tailscale.

The **Bluetooth radio** switch and **Preferred phones** (the phones cp0 tries, in order, for internet over Bluetooth,
each with its own Auto-join) are on the Bluetooth page (More > Bluetooth).

## Set up (the Connect wizard)

More > **Set up**, or scan QR 2 on the Cardputer's Set up page (a one-time sign-in, valid 10 minutes). One card per step:

1. **Password**: set the web password (once, without the old one, within 10 minutes of that sign-in).
2. **Bluetooth**: make cp0 discoverable, pair by comparing a 6-digit code, then "use my phone's Bluetooth internet" if
   your phone can share it. An iPhone can't join cp0's Bluetooth network: the step says so and is skipped (use its
   Personal Hotspot over Wi-Fi). A refused pairing comes with the reason in plain words.
3. **Wi-Fi** and your **phone's hotspot**: scan, add, test.
4. **Tailscale**: its login QR code and link.
5. **Uplink order**: which link cp0 takes its internet from first (Ethernet, Wi-Fi, phone hotspot, phone Bluetooth).
6. **Auto-find**: look for a better uplink every N seconds.
7. **Summary**: one live test per link. A link says "works" only after its test passed.

The Cardputer's screen ticks off each step, and the wizard reopens where you left it.

## Tailscale

More > **Tailscale** (Tailscale itself you install on cp0 yourself; without it the page shows the install commands).

- **Log in** shows a QR code and link: scan it with a phone signed in to your tailnet.
- Switches: **Tailscale** on/off, **Exit node** (a picker of the peers that offer one), **Offer exit node**, **Accept
  routes**, **Accept DNS**, **Serve jbweb** (jbweb at `https://<device>.<tailnet>.ts.net/` with a real certificate),
  **Log out**. Log out, Tailscale off, an exit node and, when you are viewing through Serve, Serve off ask first.
- **Peers** with Ping, and **VLANs over Tailscale** with the routes it advertises (approve them in the Tailscale admin
  console unless your tailnet approves them by itself).

## CYD screen page

More > **CYD screen**. It works with a Cheap Yellow Display (ESP32-2432S028) or the 4.3 inch ESP32-P4 board (GUITION JC4880P443) running
CYD Screen. The P4 board has its own guide: [P4 screen guide](../../../hardware/jc4880p443/docs/GUIDE.md). Cards that
need something a board doesn't have stay hidden.

<img src="./shots/cyd-page.png" width="300" alt="CYD screen page: Status and Screens">

- **Status**: Connected, Powered, what it can and can't do right now (with the reason), link, firmware, frame rate,
  mode, busy and battery. **Update firmware** installs the firmware bundled with CYD Screen.
- **Screens** (Apps mode): with Apps mode on, the CYD is a second screen. Open apps on it, close them, move the cp0 app
  up, and send the keyboard to either screen.
- **Diagnostics**, **Benchmark**, **Video test** (a test pattern, a file in Videos or a link, played as the board's
  picture), **Wi-Fi scan** and the listen-only **Monitor** with its captures.

### Settings, radios and the SD card

Every CYD Screen setting, in sections (Connection, Picture, Display, Touch, Power). Each one saves when you change it.

<img src="./shots/cyd-settings.png" width="300" alt="CYD settings: setup, Wi-Fi network, radio switches, SD card">

- **Setup**: Grove, USB, Grove power + Wi-Fi picture, or Own power + Wi-Fi. Picking a Wi-Fi setup first checks that
  the board can join (up to 20 s); set the **Wi-Fi network** fields first. The network must be one cp0 is on too.
- **Wi-Fi radio** and **Bluetooth radio** (boards with their own radios, the P4): switches. Turning Wi-Fi off while the
  board's only link is Wi-Fi asks first, because the board then stays off until you link it by cable.
- **SD card** (boards with a microSD slot, the P4):
  - **Board**: the board keeps its card.
  - **cp0 drive**: the board hands the card to cp0 as a USB drive (USB link only), and it shows on the
    [Files](#files) page.
  - **Off**: the slot is off and the card unpowered, safe to take out or swap.

  Eject the drive on cp0 before you change this: until then the board keeps it as a drive.
- **CYD sleep (plugged in)** and **CYD sleep on battery** are also on the Power page.

### Bluetooth scan (P4)

**Scan** lists the Bluetooth LE devices the board's own radio hears in 10 seconds: name, MAC (marked random when it
is), signal and company id.

<img src="./shots/cyd-ble.png" width="300" alt="Bluetooth scan card">

### Cast (P4)

Show a PC or phone on the board over Wi-Fi (VNC); a touch on the board is the mouse. The board needs CYD Screen 0.27.0
and its firmware 1.2.0 or later, and its Wi-Fi on a network your PC is on.

**Cast from the board to a PC:**

1. On the PC, run a VNC server (on a Mac: switch on "VNC viewers may control screen with password" in Screen Sharing).
2. Tap **Scan**: the board looks for 3 seconds and lists what it finds, plus the sources it has saved.
3. Tap **Cast** on a row. A row never sends a password: the board uses the one it saved, or the cast fails asking for
   one and the address goes into the form. **Use** puts a row's address into the form.
4. Or type **Host[:port]** yourself (`my-pc.local`, or `192.0.2.20:1` for display 1, or a port from 100 up), the
   **Password** (up to 8 characters) and tick **Remember password on the board** if you want. The password is sent
   once and the field is cleared; jbweb never shows or logs it.
5. **Stop** ends the cast. **Resume last** dials the last source again. **Turn Wi-Fi on** shows when the board's Wi-Fi
   is off.

<table>
<tr>
<td><img src="./shots/cyd-cast.png" width="300" alt="Cast card while casting, with found and saved sources"></td>
<td><img src="./shots/cyd-cast-ask.png" width="300" alt="Cast card: a cast asking for approval with its VNC password"></td>
</tr>
<tr><td>Casting, with what Scan found</td><td>A cast asking to come in</td></tr>
</table>

**Let a PC or phone cast to the board (Accept casts):**

1. Switch on **Accept casts from PCs and phones**.
2. On the PC or phone, start a reverse connection to the board's port 5500: droidVNC-NG's reverse connection,
   TightVNC's "attach listening viewer" or `x11vnc -connect`.
3. A device not allowed yet is asked on the board and on this card, by name and address: **Allow this time**,
   **Always allow** or **Deny**. If its VNC server wants its password, a password field shows: type it here (or on the
   Cardputer) before you allow. Tick **Save it on the board** with Always allow to keep it there. The password goes
   with your answer once, then the field is cleared.
4. **Allowed devices** start at once without asking. **Forget** one, or **Forget all**. A device is known by its
   address and desktop name: a convenience, not a check of who it is.

If the switch is on but the board isn't listening (Wi-Fi not joined, asleep, or short of memory), the card says so.

## Files

More > **Files**: Pi's home (read and write), camera photos and jbweb logs (read-only), and every USB drive.

<img src="./shots/files-usb.png" width="300" alt="Files: the P4 board's microSD card as a USB drive">

- **Place** picks where you are; breadcrumbs walk back up. Tap a folder to open it, a file for **Download**, and in a
  writable place **Rename** and **Delete** (asks first). **Upload** takes several files with progress, and **New folder**.
- **USB drives** are named by socket, make and size, for example "USB-A: SanDisk 3.2Gen1 31 GB". The first look mounts
  a drive **read-only**. **Make writable** (asks first) remounts it read-write; **Eject** (asks first) writes
  everything out and unmounts it, then you can unplug it. An unused drive is unmounted after 15 minutes (a Files setting).
  FAT, exFAT and ext4 can be written; NTFS is read-only.
- **The P4 board's microSD card**: set the board's SD card setting to **cp0 drive** (CYD screen page). The card then
  shows as a USB drive on the socket the board is plugged into (its name has "P4 microSD" in it). Eject it before you
  set the SD card back to Board or Off.
- **WebDAV**: the line under the list is the address for a file manager (user `jbweb`, the web password). On Windows,
  use the Tailscale address (see the README's WebDAV section).

cp0's own SD card is never offered.

## Power

More > **Power** (or Gear > Power and modules).

<img src="./shots/power-desktop.png" alt="Power page on a laptop: battery saver, critical battery, device, modules">

- **Tiles**: charge, current, runtime left and whether the saver is active.
- **Battery saver** (on by default): below **Start below, %** (25) while discharging, every module polls **x** times
  slower (4) and heavy modules (camera, network tools, sub-GHz) stop; they show "paused by saver" and come back by
  themselves.
- **Critical battery** (on by default): **Shut down when the battery is critical** at **2, 3 or 5 %** (default 3).
  - On battery at or below that level for 3 checks spanning 2 minutes, jbweb raises a `battery_critical` alert (ntfy
    too, if set up) and powers cp0 off cleanly.
  - It never acts in the first 2 minutes after boot (time to plug in), nor while the battery can't be read. A 0 %
    reading counts only below 3.3 V.
  - Within 2 % of the level the card warns "cp0 will shut down at N% battery. Plug in the charger to keep it on."
- **Device**: screen timeout, Wi-Fi power save, CPU governor, low-power mode, and the CYD's sleep timers.
- **Modules**: switch modules on or off and set their polling interval. A module that is off loads no code; its memory
  is freed after **Restart to free memory**.

## Maintenance and updates

More > **Maintenance**.

<img src="./shots/maint.png" width="300" alt="Maintenance: Updates">

**Updates** lists newer releases of the installed apps (JumpBox, LanProbe, jbweb, CYD Screen, Terminal) from this
project's GitHub Releases page. Nothing installs by itself.

1. Under **App update**, type the web password and switch on **Allow app updates** (off by default: the install runs
   as root).
2. jbweb checks once a day, or tap **Check now**. Home says "Updates available" when there is something to install.
3. Tap **Install** on a row (it asks for the web password again). jbweb downloads the package and checks it against
   the release's `SHA256SUMS` file, its name and version. A mismatch, a missing checksum line or a short download stops
   the install and deletes the files.
4. The **Update log** follows the install. Updating JumpBox restarts the hotspot (the page asks first; a phone may have
   to rejoin); updating jbweb drops the page for a few seconds and it comes back on its own.

A row with a note is listed but can't be installed yet, for example "No checksums: not offered". With **Allow app
updates** on you can also upload a `.deb` (8 MB at most). The same page has the **web password** change and **backup
and restore** of the JumpBox settings (restore needs JumpBox off).

The **Add-ons** part of Updates is only for the private add-on package (a GitHub token with read-only access).

## Other pages

| Page | Where | In short |
|---|---|---|
| OnSite | bottom bar | Camera snapshot, H.264 live view (https), photos, timelapse, motion alerts; Listen; two-way intercom (https) |
| Remote Control | More | Web shell (as pi) and the screen mirror with remote keys; in Apps mode pick cp0 or the CYD, and clicks are its touchscreen |
| Serial console | More | A USB-serial adapter or the Grove UART in the browser, with logs in Files |
| USB/IP | More | Share a USB device with a PC (locked to loopback, the hotspot and Tailscale) |
| Bluetooth | More | Radio switch, Make discoverable, pairing by code, the Bluetooth network and serial console, preferred phones |
| BLE explorer | More | Bluetooth LE services: read, write, notify |
| Net tools | More | Find devices, port scan, TLS, DNS, whois, path |
| Links | bottom bar | Radio links over SNMP (Cambium PMP 450), alignment, colour code |
| Sub-GHz | More | The Cap CC1101: spectrum, monitor, sensors, range test, NFC |
| Backups | More | SFTP, and FTP on demand, for radio configuration backups |
| Firewall | More, or the header shield | What can reach cp0 from where, timed openings, banned addresses, custom rules |
| Health & GPS, Schedule, Jobs & Alerts, System | More | Graphs, gpsd fix, timed actions, the log and ntfy alerts, versions, services and scripts |

How each of these works is in the [README](../README.md) under Reference.

## Taking these screenshots

The images come from a small harness, with no device: `tools/shots/serve.mjs` serves the pages and answers their
APIs with sample data, and `tools/shots/shoot.mjs` captures them with headless Edge or Chrome (Node.js 22 or later).
From the repo root:

```sh
node apps/jbweb/tools/shots/serve.mjs &
node apps/jbweb/tools/shots/shoot.mjs          # every image into apps/jbweb/docs/shots/
node apps/jbweb/tools/shots/shoot.mjs power    # just one
```
