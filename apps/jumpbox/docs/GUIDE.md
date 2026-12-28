# What you can do over each connection

This guide is for **JumpBox 0.10.0**, **jbweb 0.17.0** and **CYD+ 0.34.1** on the M5Stack CardputerZero
("cp0"). It shows the ways you can reach cp0, what each one gives you, and the features behind them. The details
live in each app's README: [JumpBox](../README.md), [jbweb](../../jbweb/README.md),
[CYD+](../../cydscreen/README.md). How to use each jbweb page: the [jbweb guide](../../jbweb/docs/GUIDE.md).

Three apps work together on cp0:

- **JumpBox**: `jumpboxd`, a service that runs the hotspot, the VLANs, the uplink, Tailscale and the always-on
  firewall, and `jumpbox`, the screen app on cp0's own 320x170 screen that controls it.
- **jbweb**: a web app on port 8780 (and https on 8443) for your phone or laptop: the JumpBox controls plus a shell,
  the screen mirror with remote keys, files, the intercom, the camera, serial consoles and more.
- **CYD+** (optional): a Cheap Yellow Display (ESP32-2432S028) as a second, touch screen for cp0, linked by
  Grove, USB or Wi-Fi, or the 4.3 inch ESP32-P4 board (GUITION JC4880P443; see the
  [P4 screen guide](../../../hardware/jc4880p443/docs/GUIDE.md)), linked by USB or Wi-Fi, which a PC or phone can also
  cast to.

![Connections, the start page of the JumpBox screen app](./shots/connections.png)

## What's new

Since the last public releases (JumpBox 0.4.0, jbweb 0.10.0):

- **Tailscale from the screen and from jbweb** (JumpBox 0.5, jbweb 0.11): log in with a QR code, exit node, Offer exit
  node, Accept routes, Accept DNS, Serve jbweb.
- **The Connect wizard** (JumpBox 0.6, jbweb 0.12): a Set up page on the screen with two QR codes, then cards on the
  phone; the uplink order now covers the phone's hotspot and the phone's Bluetooth internet, with auto-find.
- **Connections and touch** (JumpBox 0.7): the Connections tab first, and taps on the CYD.
- **Your tabs and the CYD tab** (JumpBox 0.8): pick the screen app's tabs and their order, on the screen or from jbweb.
- **Radios and auto-join** (JumpBox 0.9, jbweb 0.15): Wi-Fi and Bluetooth radio switches that survive a reboot, a
  preferred order for saved Wi-Fi networks and phones, each with Auto-join.
- **The P4 board** (CYD+ 0.26 and 0.27, jbweb 0.15.1 and 0.16): radio switches, a Bluetooth scan, its microSD
  card as a cp0 drive, and Cast: a PC or phone shown on the board over VNC, or casting to it once you approve it.
- **Critical battery** (jbweb 0.15.2): a clean shutdown at 2, 3 or 5 % instead of a flat-battery reboot loop.

## Ways in

The screen app's **Connections** tab shows them all: an **In** line with the live ways in, an **Out** line with the
uplink and whether the internet answers, and six tiles (Wi-Fi, Ethernet, Tailscale, Phone, USB, Hotspot). jbweb's
Home shows the same, and draws how *your* browser reaches cp0.

![jbweb Home: how you are connected](../../jbweb/docs/shots/home-connectivity.png)

### JumpBox hotspot (cp0's own Wi-Fi)

**Connect:** on cp0, JumpBox > Status > **JumpBox** (or `H` from any tab). Open the **Join** tab and scan its QR
code with the phone, or type the name (`JumpBox-XXXX`) and the password shown. The phone gets a `10.77.0.x`
address (the default hotspot subnet is 10.77.0.0 with mask 255.255.255.0); cp0 is `10.77.0.1`.

**What you can do:** everything. jbweb at `http://cp0.local` (or `http://10.77.0.1`), and `https://10.77.0.1:8443` for the intercom
microphone, H.264 live camera and WebDAV (the first visit shows a certificate warning; jbweb can hand you its
certificate to trust once). SSH (22) and SFTP (2222). Reach the VLANs on the Ethernet port by IP, and the internet
through the uplink when internet passthrough is on. USB/IP while you share a device, FTP while its window is open.

**Limits:** WPA2 (AES). While the hotspot runs, the one Wi-Fi radio is shared with cp0's own Wi-Fi uplink, and a
station move to another channel briefly drops phones. With no client for `idle_off_min` minutes the hotspot turns
itself off.

![Join tab: scan to join the hotspot](./shots/join.png)
![Join tab: scan to open the web page](./shots/join-web.png)

### Phone Bluetooth tethering (Android)

**Connect:** pair the phone with cp0 (the Connect wizard's Bluetooth card: compare a 6-digit code), turn on
Bluetooth tethering on the phone, and pick "use my phone's Bluetooth internet". cp0 joins the phone's Bluetooth
network as a client. The Status tab's Bluetooth row then shows `phone: open <address>:8780`.

**What you can do:** cp0 takes its internet from the phone (uplink kind `phone-bt`), and the phone's browser reaches
jbweb on cp0's address on that link (the firewall's `phone` zone: SSH, jbweb 8780 and 8443, mDNS). With auto-find on,
cp0 rejoins the tether whenever it is missing, even with JumpBox off.

**Limits:** an iPhone can't join cp0's Bluetooth network: the wizard says so and skips the step; use the iPhone's
Personal Hotspot over Wi-Fi instead. SFTP, FTP and USB/IP are not open in the `phone` zone.

### Phone hotspot

**Connect:** save the phone's hotspot on cp0 (the Connect wizard's Wi-Fi card). cp0's Wi-Fi
joins it like any network, in the place `uplink_order` gives `phone-hotspot`.

**What you can do:** cp0 and the JumpBox hotspot's clients get the phone's internet, and the phone reaches jbweb and
SSH on cp0's address on the phone's hotspot (the `phone` zone). This is the way for an iPhone.

**Limits:** give the phone's hotspot a password: with an open hotspot, any network of the same name gets the `phone`
zone. As with Bluetooth, SFTP, FTP and USB/IP stay closed there.

### Site Wi-Fi or Ethernet (the uplink)

**Connect:** cp0's **Wi-Fi** tab lists saved networks and **+ Add network** joins a new one (the password shows as you type it). The
Ethernet port takes a cable to a switch; VLAN profiles (the **VLANs** tab) bring up tagged or native interfaces with a
static address or DHCP.

**What you can do:** internet for cp0 and its hotspot clients, Tailscale, update checks and ntfy alerts. From the site
network: SSH (22, rate limited) on Wi-Fi and Ethernet, plus SFTP (2222) and the timed FTP window on Ethernet and the
VLANs, which is how radios push their configuration backups to cp0. A Wi-Fi network can have a **via** network:
Connect joins *via* first, waits for Tailscale, then joins the target, and goes back to *via* if Tailscale doesn't
come up there.

**Limits:** jbweb is never served to the Wi-Fi or Ethernet side: use the hotspot, a phone link or Tailscale. While the
hotspot runs, connections from the LAN to cp0's Wi-Fi address stop being delivered after about a minute (one radio
for both).

![Wi-Fi tab: joining Work-Corp via the Phone network](./shots/wifi-via.png)

### Tailscale

**Connect:** install Tailscale on cp0 yourself (`curl -fsSL https://tailscale.com/install.sh | sh`). Then the
screen's **Tailscale** tab (or jbweb's Tailscale page) logs in with a QR code: scan it with a phone on your tailnet
account. Switch on **Serve jbweb** to reach jbweb at `https://<device>.<tailnet>.ts.net/` with a real certificate.

**What you can do:** jbweb from anywhere on your tailnet, with https, so the intercom microphone, H.264 live camera
and WebDAV (including Windows' Map network drive) work. SSH, SFTP and USB/IP (while sharing). **VLANs over
Tailscale** (Settings > Tailscale routes) advertises the VLAN profiles' networks, so tailnet devices reach the gear
behind cp0. Pick an exit node (cp0 keeps LAN access through it), offer cp0 as one, and switch Accept routes and Accept
DNS.

**Limits:** you approve advertised routes in the Tailscale admin console unless your tailnet auto-approves them. FTP
over Tailscale only with "Allow FTP over Tailscale" ticked. The READMEs note that the serve and login command lines
still need checking on a device.

![Tailscale tab](./shots/tailscale.png)
![Tailscale login: scan the QR code with your phone](./shots/tailscale-login-qr.png)
![Tailscale exit node picker](./shots/tailscale-exit-node.png)

### USB device mode (a computer on the USB-C cable)

**Connect:** set cp0's USB switch to device mode and turn on ADB (Settings > Developer > ADB), then plug the right-hand
USB-C port into a Windows PC. From the repo, `.\tools\device\cz.ps1 web` forwards jbweb over ADB and opens
`http://127.0.0.1:8780`.

**What you can do:** all of jbweb as if on the device itself (it answers on 127.0.0.1), with Remote Control > Screen
opened for you: cp0's display and its keys from the PC. `adb shell` gives a root shell on cp0.

**Limits:** in device mode the USB hub is off, so the Ethernet port, USB-A and the other USB sockets are off too
(no VLANs, no USB CYD). cp0 can't tell a computer from a charger on that port: the USB tile says "Dev mode", and
jbweb's Home says "device mode" unless your browser comes in over it. In device mode cp0 has been seen not to charge through USB-C2, from a computer or a charger: switch back to host mode to charge.

### The CYD link (Grove UART, USB or Wi-Fi)

The P4 board links by USB (picture over USB bulk) and, with its Wi-Fi radio on and a network set, goes on over Wi-Fi
when the cable is pulled; how to connect it is in the [P4 screen guide](../../../hardware/jc4880p443/docs/GUIDE.md).
The rest of this section is about the CYD.

**Connect:** plug the CYD into cp0's **USB-A** port (A-to-micro or A-to-C cable; the USB switch on HUB), or wire it to
the **Grove** port (about twice as fast). Open **CYD+**; its Tools page flashes the CYD's firmware. To keep it
going with the cable out, set a Wi-Fi network on the Connection page and turn on **Wi-Fi fallback**: the CYD then
links to cp0 over Wi-Fi (a network cp0 is on too, such as its own hotspot).

**What you can do:** the CYD mirrors cp0's screen with touch keys under it, or extends it (apps open on the CYD), or
swaps; in Apps mode it is a second desktop with a Home page and an app grid. **Touch to cp0** sends raw touches.
From jbweb: the CYD page (status, setup, settings, video), Home's CYD card and drawing, and the screen mirror's
**cp0 / CYD** selector in Apps mode, whose clicks are the CYD's touchscreen. On cp0: the JumpBox **CYD** tab and the
Connections strip.

**Limits:** the Wi-Fi monitor needs USB or Grove (the radio can't be on a network and listen at once). Over Wi-Fi the
CYD is not put into deep sleep, costs it about 100 mA more, and the stream is not encrypted (the network's WPA2
protects it).

![Connections on the CYD: the touch layout](./shots/connections-touch.png)

## At a glance

| Feature | Hotspot | Phone BT tether | Phone hotspot | Site Wi-Fi / Ethernet | Tailscale | USB device mode | CYD link |
|---|---|---|---|---|---|---|---|
| jbweb pages | ✓ | ✓ | ✓ | — | ✓ (Serve) | ✓ (127.0.0.1) | — |
| jbweb over https | ✓ (8443) | ? | ? | — | ✓ (real certificate) | ? | — |
| Screen mirror and remote keys | ✓ | ✓ | ✓ | — | ✓ | ✓ | CYD mirrors cp0 |
| Web shell | ✓ | ✓ | ✓ | — | ✓ | ✓ | — |
| SSH | ✓ | ✓ | ✓ | ✓ (rate limited) | ✓ | `adb shell` | — |
| Files and WebDAV | ✓ (WebDAV over https) | ✓ (Files page) | ✓ (Files page) | — | ✓ | ✓ | — |
| SFTP / FTP backup server | ✓ | — | — | Ethernet and VLANs | SFTP; FTP if allowed | — | — |
| Intercom: listen | ✓ | ✓ | ✓ | — | ✓ | ✓ | — |
| Intercom: talk (needs https) | ✓ (8443) | ? | ? | — | ✓ | ? | — |
| Camera live view | ✓ (H.264 on 8443) | ✓ | ✓ | — | ✓ (H.264) | ✓ | — |
| USB/IP sharing | ✓ | — | — | — | ✓ | — | — |
| Reach the VLANs by IP | ✓ | — | — | — | ✓ (Tailscale routes) | — | — |
| Internet for hotspot clients | (they are on it) | ✓ (uplink) | ✓ (uplink) | ✓ (uplink) | exit node | — | — |
| CYD mirror, touch and settings | jbweb CYD page | jbweb CYD page | jbweb CYD page | — | jbweb CYD page | jbweb CYD page | ✓ |

"—" means that connection doesn't offer it (the firewall keeps it closed there, or there is no path). "?" means the
READMEs don't say: for example the https certificate names the hotspot gateway, 127.0.0.1 and cp0's host names, not
a phone link's address.

## Features

### The JumpBox screen app

Tabs (the number keys jump to them; the arrow keys and Enter do the rest, or touch on the CYD):

1. **Connections**: the In and Out lines, six tiles, and a CYD strip when a CYD is linked.
2. **Status**: each link with a detail line, JumpBox on/off, Hotspot only, **Call** (rings the web intercom and opens
   a call screen), battery time left. Red and amber bars on every tab say when the audio line is open, a web shell is
   open, someone has remote control, or a USB device is shared.
3. **Ports**: one row per physical port (Ethernet, USB-A, USB-C 1/2, console, power, Grove, Cap, HDMI, audio, camera,
   SD) with what is on it; Enter for details, and an I2C scan on Grove.
4. **Wi-Fi**: saved networks, + Add network, via chains.
5. **Tailscale**: log in by QR code, on/off, exit node, offer exit node, accept routes, accept DNS, Serve jbweb, log out.
6. **Join**: the hotspot's QR code, name and password; Enter (or a tap) swaps to the web page's QR code and back.
7. **VLANs**: profiles (name, VLAN, address, gateway, DNS), each turned on or off.
8. **Settings**: screen timeout, hotspot idle off, internet to phones, start on boot, Tailscale routes, auto-find,
   uplink order, via wait, Wi-Fi power save, CPU, tabs, **Wi-Fi radio**, **Bluetooth radio**, Wi-Fi name and
   password, hotspot subnet, web address, web password, Set up, firewall safe mode, screen PIN, low power.
9. **CYD+** (where CYD+ is installed): its Status, Picture, Screens, Video and Settings pages.

**Settings > Tabs** picks which tabs show and in what order (jbweb's JumpBox page has the same editor).

![Status](./shots/status.png)
![Ports](./shots/ports.png)
![VLANs](./shots/vlans.png)
![Settings](./shots/settings.png)
![Settings, further down: tabs, the radio switches, the hotspot and Set up](./shots/settings-radios.png)
![The CYD tab's Settings page](./shots/cyd-settings.png)
![The tabs editor](./shots/tabs-editor.png)

### jbweb

The bottom bar has **Home**, **OnSite**, **Links** and **More** (Gear > Tabs swaps the middle three). How to use
each page: the [jbweb guide](../../jbweb/docs/GUIDE.md).

- **Home**: the Connections card (In and Out lines, six tiles), a live drawing of cp0 with its ports and how you are
  connected (Connectivity), the I/O ports and buses (I/O & Buses; tap a port for details and actions), a CYD card,
  "Live right now", and Quick Launch tiles.
- **OnSite**: the camera (snapshot, live view, timelapse, motion alerts), Listen, and the two-way **intercom**.
- **Links**: Cambium PMP 450 radios over SNMP: read a radio, alignment (also full screen on cp0), color code.
- **More**: JumpBox (on/off, profiles, cp0's Wi-Fi with the Wi-Fi radio and a preferred order, Screen tabs), Set up
  (the Connect wizard), Tailscale, Reach (ping and trace), Shell, Screen, Serial (USB adapters and the Grove UART), USB
  passthrough (USB/IP), Files and WebDAV (USB drives, and the P4 board's microSD card as one), Backup server (SFTP, FTP
  on demand), Bluetooth (the Bluetooth radio, preferred phones), Sub-GHz tools for the Cap CC1101, network tools, the
  CYD page (settings, radios, SD card, Bluetooth scan and Cast on the P4), Device health, Location, Power (battery saver,
  critical battery), Schedule, Alerts (ntfy), Jobs, Log, Maintenance (web password, backup and restore, app updates),
  System and Firewall.

![jbweb Home: I/O and buses](../../jbweb/docs/shots/home-io.png)
![jbweb JumpBox page](../../jbweb/docs/shots/jumpbox-page.png)
![jbweb CYD page](../../jbweb/docs/shots/cyd-page.png)
![jbweb CYD page: Cast on the P4 board](../../jbweb/docs/shots/cyd-cast.png)
![jbweb More](../../jbweb/docs/shots/more.png)

### CYD+

The CYD+ app on cp0 has eight pages: Status, Picture (Mirror, Extend, Swap or Apps mode; scaling, key bar,
encoding), Connection (Grove, USB or Wi-Fi), Touch (touch keys, Touch to cp0), Power (brightness, sleep), Tools
(firmware, benchmark, Wi-Fi scan and the listen-only Wi-Fi monitor with the CYD's own radio), Video (a link, a file or
a test pattern on the CYD) and Screens (apps on the CYD, which keyboard they get).

![CYD+: Status](../../cydscreen/docs/shots/status.png)
![CYD+: Picture](../../cydscreen/docs/shots/picture.png)
![CYD+: Connection](../../cydscreen/docs/shots/connection.png)
![CYD+: Power](../../cydscreen/docs/shots/power.png)
![CYD+: Tools](../../cydscreen/docs/shots/tools.png)
![CYD+: Screens](../../cydscreen/docs/shots/screens.png)

### Power and reconnecting

| What | Setting | What it does |
|---|---|---|
| Uplink order | `uplink_order` | which kind of link cp0 takes its internet from, best first: `ethernet`, `wifi`, `phone-hotspot`, `phone-bt` |
| Auto-find | `autofind`, `autofind_every`, `autofind_preempt` | looks for a better uplink every 30-600 s; never switches while the link is in use, unless preempt is on |
| Bluetooth tether rejoin | (auto-find) | rejoins the phone's Bluetooth tethering when it is missing, the wait doubling from 1 to 10 minutes, also with JumpBox off |
| Via chains | `via_wait` | how long (5-300 s) a Wi-Fi "via" join waits for Tailscale |
| Start on boot | `start_on_boot` | JumpBox comes on at boot; after a crash or power loss it comes back as it was either way |
| Hotspot idle off | `idle_off_min` | the hotspot (and routing, unless Tailscale routes are on) goes off with no client for 5-240 minutes |
| Low power | Settings > Low power on the screen; also among jbweb's device controls | cp0's low-power mode |
| Battery saver | jbweb Power page | slows every jbweb module's polling below a battery level, and pauses the heavy modules (camera, network tools, sub-GHz) |
| Critical battery | jbweb Power page | on battery at or below 2, 3 or 5 % (default 3) for 2 minutes, jbweb shuts cp0 down cleanly; never in the first 2 minutes after boot |
| Radios | `wifi_radio`, `bt_radio` | the Wi-Fi and Bluetooth radios on or off, kept across reboots; with Wi-Fi off the hotspot can't start |
| Auto-join | `wifi_order`, `wifi_autojoin`, `bt_pref`, `bt_autojoin` | moves to a higher preferred Wi-Fi network in range; with no uplink, tries the preferred phones in order; never while the link is in use |
| Screen timeout | `screen_timeout` | the screen dims at half the time and turns off at the timeout |
| Wi-Fi power save | `wlan_powersave` | Wi-Fi power save while the hotspot is off |
| CPU governor | `cpu_governor` | `powersave`, `ondemand` or `conservative` |
| CYD sleep | `sleep_after`, `battery_sleep_after` | "Sleep after dark (plugged in)" and "Sleep on battery": how long after cp0's screen goes dark the CYD goes to sleep |

### The Connect wizard

On a new cp0 the screen opens its **Set up** page by itself (or Settings > Set up, or jbweb's More > Set up). Scan QR
1 to join the hotspot, then QR 2 to sign in to jbweb on the phone with no typing (one use, 10 minutes). The phone then
walks through the web password, Bluetooth, Wi-Fi and the phone's hotspot, Tailscale, the uplink order and auto-find,
and ends with a summary that tests each link. The screen ticks off each step.

![Set up 1 of 3: join the hotspot](./shots/setup-join.png)
![Set up 2 of 3: open the setup page](./shots/setup-phone.png)
![Set up 3 of 3: continue on the phone](./shots/setup-progress.png)

## Install

Download the debs from the Releases page and copy them to `~/debs` on cp0 (`mkdir -p ~/debs`). JumpBox first, then a
reboot (so user `pi` joins group `jumpbox`), then jbweb and, if you have a CYD, CYD+:

```sh
cd ~/debs
sudo apt install ./jumpbox_0.10.0_arm64.deb
sudo reboot
```

```sh
cd ~/debs
sudo apt install ./jbweb_0.16.0_all.deb
sudo apt install ./cydscreen_0.27.0_arm64.deb
```

- If you are connected over cp0's own hotspot, a JumpBox upgrade restarts the hotspot and your session drops: the
  JumpBox README shows how to run the install so it finishes anyway.
- CYD+ builds its virtual-screen module for the running kernel, so it needs internet for the kernel headers. Log
  out and in again (or reboot) after its first install.
- Tailscale is not installed by any of them: install it yourself if you want it.
- JumpBox and jbweb load private add-ons when an add-on package built for the exact same version is installed; the
  version then shows as `<version> private`. None is needed, and these packages ship none.
- Later updates: jbweb's Maintenance page lists newer releases and installs one on tap, after checking it against the
  release's `SHA256SUMS`.
