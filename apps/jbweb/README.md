# JumpBox Web (jbweb)

A phone-friendly web hub for the M5Stack CardputerZero. It runs next to the [JumpBox](../jumpbox/README.md) hotspot and
talks to JumpBox's service, `jumpboxd`, over its control socket. From a phone or laptop browser you get:

- **The JumpBox controls**: hotspot on/off, VLAN profiles, cp0's own Wi-Fi with a preferred order, the Wi-Fi and
  Bluetooth radios, a reach tester, the Connect wizard, Tailscale (login by QR code, exit node, Serve jbweb), and a
  **Firewall** page that shows what can reach the CardputerZero from where.
- **Home**: the Connections card and a live drawing of the CardputerZero with its ports and how you are connected to it.
- **On site**: the camera (live view, photos, timelapse, motion alerts), a two-way **intercom** and listen-in.
- **Remote control**: a **web shell**, the **screen mirror** with remote keys, **serial consoles** (USB adapters and the
  Grove UART), **USB/IP** sharing of a USB device with a PC, **Bluetooth** (a network and a serial console over
  Bluetooth, preferred phones, a BLE explorer).
- **A second screen**: the CYD or ESP32-P4 board's status, settings (radios, SD card) and firmware, its Wi-Fi and
  Bluetooth scans, and **Cast**: a PC or phone shown on the P4 board over VNC, or casting to it once you approve it.
- **Files**: the CardputerZero's files, USB drives (the P4 board's microSD card too) and photos in the browser and over
  WebDAV; an SFTP/FTP **backup server** for radio configurations.
- **Tools**: network tools (find devices, port scan, DNS, path...), radio links (Cambium PMP 450 over SNMP, alignment),
  the Cap CC1101 sub-GHz tools; device health, GPS, power (battery saver, clean shutdown on a critical battery),
  schedules, alerts (with ntfy), a job log, backup/restore and app updates from GitHub Releases.

Pure Python standard library: no pip, no internet needed. jbweb does nothing useful without `jumpboxd`.

**How to use each page, with screenshots: [docs/GUIDE.md](./docs/GUIDE.md).** What you can do over each connection:
[the JumpBox guide](../jumpbox/docs/GUIDE.md).

<table>
<tr>
<td><img src="./docs/shots/home.png" width="250" alt="Home: Connections card and the drawing of cp0"></td>
<td><img src="./docs/shots/cyd-cast-ask.png" width="250" alt="CYD+ page: a cast asking to come in"></td>
<td><img src="./docs/shots/files-usb.png" width="250" alt="Files: a USB drive"></td>
</tr>
</table>

## What's new since 0.10.0

0.10.0 was the last public release; this is 0.17.0 (it needs jumpbox 0.9.0; the web address setting needs 0.10.0). In short (each line is under Versions):

- **Tailscale page**: log in with a QR code, exit node, Offer exit node, Accept routes and DNS, **Serve jbweb**, peers.
- **Connect wizard** (More > Set up): signed in by scanning the Cardputer's QR code; password, Bluetooth, Wi-Fi and
  the phone's hotspot, Tailscale, uplink order, auto-find, and a summary that tests each link.
- **Phone links**: jbweb answers on cp0's address on your phone's Bluetooth tethering or hotspot.
- **Home**: the Connections card (same words as the Cardputer's screen), a CYD card, the CYD drawn on cp0.
- **Radios and preferred links**: Wi-Fi and Bluetooth radio switches, a preferred Wi-Fi order and preferred phones,
  each with Auto-join; the Cardputer's screen tabs set from the JumpBox page.
- **The P4 board** on the CYD page: radio switches, a Bluetooth scan, the SD card setting, and **Cast** with Accept
  casts, approving a device (with its VNC password) and a list of allowed devices.
- **Critical battery**: a clean shutdown at 2, 3 or 5 % instead of a flat-battery reboot loop.

In this README, "cp0" means the CardputerZero.

## What you need

- A **CardputerZero** with the stock launcher and the user `pi`, and **JumpBox** installed first (jumpbox 0.8.0 or
  later; jbweb 0.17.0 needs jumpbox 0.9.0).
- A **phone or laptop** with a browser, on the JumpBox hotspot or on your tailnet (Tailscale, optional).
- Optional hardware for some pages: the CM0 camera (`rpicam-apps`), a USB-serial adapter, M5Stack's Cap CC1101, a CYD
  running CYD+, gpsd for Location.

## Install

On cp0, with the debs from the GitHub Releases page in `~/debs` (`mkdir -p ~/debs`, then copy them there). JumpBox
first, then jbweb:

```sh
sudo apt install ~/debs/jumpbox_0.9.0_arm64.deb
sudo apt install ~/debs/jbweb_0.17.0_all.deb
```

- The package installs the `jbwebd` service (enabled on first install, runs as user `jbweb`, member of group
  `jumpbox`), compiles its bytecode, and creates `/etc/jbweb` and `/var/lib/jbweb`. An upgrade keeps a service you
  disabled.
- It pulls in Debian's `usbip`, `kmod`, `mount`, `util-linux`, `openssh-server`, `passwd`, `iproute2`, `bluez`,
  `python3-dbus`, `python3-gi`, `dnsmasq-base` and `psmisc`, and recommends the network tools (`nmap`, `dnsutils`,
  `mtr-tiny`, `whois`, `nbtscan`, `fping`, `curl`, `openssl`); a missing one shows "not installed" on its page.
- Small helpers run as `pi` (shell, files, audio) and as root (a fixed list of verbs, through polkit); see Security
  notes under Reference.

Check it on cp0:

```sh
systemctl status jbwebd
journalctl -u jbwebd -e
```

## First use

Quickest: on a new cp0 the JumpBox screen opens its **Set up** page by itself (or Settings > Set up on the screen, or
More > Set up here). Scan QR 1 to join the JumpBox hotspot, then QR 2 to sign in on this page with no typing, and
follow the cards: password, Bluetooth, Wi-Fi and your phone's hotspot, Tailscale, the uplink order and auto-find, then a
summary that tests each link. An iPhone can't join cp0's Bluetooth network: that step is skipped, use its Personal
Hotspot over Wi-Fi. Or do it by hand:

1. Set the web password on cp0: in the JumpBox app, **Settings > Web password** (8 to 63 characters, no spaces), or
   `sudo -u jbweb jbweb passwd`.
2. Turn the JumpBox hotspot on (JumpBox app on cp0) and join its Wi-Fi from your phone.
3. Open `http://10.77.0.1:8780` (the hotspot's gateway; it follows JumpBox's subnet setting) and log in.
4. For the microphone (intercom) and H.264 live video, use the secure page `https://10.77.0.1:8443`. The first visit
   shows a certificate warning: see HTTPS on the hotspot under Reference to trust this JumpBox once.
5. From anywhere on your tailnet: install Tailscale on cp0, log in on the Tailscale page, switch on **Serve jbweb**,
   then open `https://<device>.<tailnet>.ts.net/` (see Tailscale under Reference).
6. Later updates: when cp0 has internet, Maintenance > **Updates** lists newer releases of the installed apps (Home
   says "Updates available"). Turn on **Allow app updates** once, then tap **Install** (see Maintenance and updates
   under Reference).

## Build from source

jbweb is pure Python and its package is architecture `all`, so build it on any Linux or WSL with `dpkg-deb`, from the
repo root:

```sh
bash apps/jbweb/packaging/build-deb.sh            # -> apps/jbweb/dist/jbweb_0.17.0_all.deb
```

Copy it to `~/debs` on cp0 and install it as above:

```sh
ssh pi@<cp0-address> mkdir -p debs
scp apps/jbweb/dist/jbweb_0.17.0_all.deb pi@<cp0-address>:debs/
```

The version lives in one place, `__version__` in `jbweb/__init__.py` (and `app-builder.json` repeats it); the page
footer and the Maintenance page show it as "jbweb <version>".

## Tests

From the repo root, on Linux or WSL (Python 3.11 or later; Node.js 18 or later for the page tests):

```sh
(cd apps/jbweb && python3 -m unittest discover -s tests -t .)
(cd apps/jbweb && node --test tests/*.mjs)
sudo bash apps/jbweb/tests/test_packaging.sh       # builds the .deb and checks it (root and dpkg-deb)
```

`sh apps/jbweb/tests/run.sh` runs the Python tests and, when root with `dpkg-deb`, the packaging checks.

## License

Our code is under the **PolyForm Noncommercial License 1.0.0**: you may use, change and share it, for any
noncommercial purpose, free of charge. You may not sell it, and you must keep the credit line (elsattchmo) when you
share it. The full text is in `LICENSE` at the top of the repo and in `packaging/copyright`.

Two vendored browser libraries keep their own **MIT** licences: the QR code generator (`static/vendor/qrcodegen.js`,
Project Nayuki) and xterm.js 5.3.0 (`static/vendor/xterm/`, with its `LICENSE`). Both are listed in
`packaging/copyright`, which the package installs as `/usr/share/doc/jbweb/copyright`.

## Reference

Everything below is detail for when you want to know how something works.

## Versions

One line per version; the newest last.

- 0.1.0: first release: status, jobs, alerts, maintenance.
- 0.2.0: camera with H.264 live, intercom, web shell, screen mirror with remote keys, Tailscale serve support.
- 0.2.1: shell, screen mirror and camera start only when asked.
- 0.3.0: redesigned web UI (themes, Home, tool tiles, settings sheets); System page with versions, scripts and services.
- 0.3.1-0.3.3: changes to the add-on modules only.
- 0.3.5: H.264 live on Firefox for Android (Media Source, fragmented MP4).
- 0.4.0: serial console, USB passthrough (USB/IP), the I/O page.
- 0.4.1: Files page and WebDAV; USB drives mounted on demand; USB/IP locked down to loopback, Tailscale and the hotspot.
- 0.4.2: backup server (SFTP, FTP on demand) for radio configuration backups.
- 0.4.3: Firewall page on JumpBox's always-on guard; alerts for repeated failed logins and bans.
- 0.5.0: bottom nav, Home with Quick Launch, OnSite (camera and intercom), Remote Control, themes.
- 0.5.1: Bluetooth in and out: network and serial console over Bluetooth, pairing by code, BLE explorer.
- 0.5.2: Sub-GHz tools for the Cap CC1101 (spectrum, monitor, sensors, range test, NFC).
- 0.5.3: Firewall page: how you are connected, what is blocked, Allow this, custom rules.
- 0.5.5: Links: direct radio (Cambium PMP 450 over SNMP), alignment, color code; the Cambium firewall switch.
- 0.5.6: device controls: power source, Replug, camera off, low-power mode, screen PIN.
- 0.5.8: changes to the add-on modules only.
- 0.5.9: Home is an interactive drawing of cp0; the I/O page folds into it.
- 0.5.10: 0.5.8 and 0.5.9 in one install.
- 0.5.11: changes to the add-on modules only.
- 0.5.12: one vocabulary for how cp0 is connected (Wi-Fi, Hotspot, JumpBox, Tailscale).
- 0.5.13: list rows never squeeze their text.
- 0.5.14: remote keys go into the built-in keyboard's own device.
- 0.5.15 (never installed): the CYD's Wi-Fi as cp0's second network; dropped in 0.5.17.
- 0.5.16: CYD screen page; network tools; upgrading from jbweb's own shell works.
- 0.5.17: the CYD second-network controls are gone.
- 0.5.18: CYD settings in sections, choices by name.
- 0.6.0: CYD page: status lines, setup cards, video test.
- 0.6.1: CYD video test: picture size and quality.
- 0.6.2: JumpBox page: manage cp0's Wi-Fi from the phone.
- 0.6.3: Tailscale shows "Connected (login server blocked here)".
- 0.6.4: CYD page: the Wi-Fi network fields always show.
- 0.6.5: CYD page: video quality 30 to 95.
- 0.6.6: CYD page: a link pasted inside other text plays.
- 0.7.0: CYD page: video controls and a list of the files in Videos.
- 0.8.0: CYD apps (Apps mode): the Screens card, and the screen mirror shows the CYD's screen too.
- 0.9.0: public release: one package for everyone (optional add-on modules come as a separate package, and the version
  then shows as "0.9.0 private"), licences, documentation addresses.
- 0.10.0: app updates from GitHub releases on the Maintenance page (daily check, install on tap, SHA256SUMS checked).
- 0.11.0: the Tailscale page: log in with a QR code, Tailscale on and off, exit node, Offer exit node, Accept routes,
  Accept DNS, Serve jbweb (no more typing `tailscale serve`), peers with Ping, VLANs over Tailscale; needs JumpBox 0.5.0.
- 0.12.0: the Connect wizard (More > Set up, signed in by scanning the Cardputer's QR code); Bluetooth pairing
  diagnostics with the reason in plain words; the busy signals (`busy shell|screen|files|page`) that keep an uplink
  switch from interrupting you; the "Hotspot clients' internet from" setting is gone (the uplink order replaces it);
  needs JumpBox 0.6.0.
- 0.12.1: jbweb also listens on cp0's address on the phone's Bluetooth tether or hotspot (the firewall's phone zone), so the
  phone's browser reaches it there.
- 0.12.2: Home's JumpBox card shows a Phone tile while cp0 is on the phone's Bluetooth tethering, with the address to open.
- 0.12.3: the phone-link address stays bound when jumpboxd is busy for a moment (it was dropped and re-added every few seconds).
- 0.12.4: Screen mirror: the CYD shows what the CYD really shows (cydscreen 0.21.0's `frame`), in every mode, and with control a click or finger on it is the CYD's touchscreen.
- 0.12.5: Home shows a CYD card while one is connected (link, what it shows, power, touch, Screen and Open CYD). The Cap says what the last Detect found, never "Attached"; Detect names Sub-GHz CC1101, and NFC only when it answers.
- 0.13.0: Home shows a Connections card (path banner and six tiles) in the same words as the JumpBox screen app; turning the hotspot off with clients connected asks first.
- 0.14.0: JumpBox page: a Screen tabs editor (order, show/hide; saved live to the screen app), Via wait, and a CYD diagnostics card; a link-local 169.254.1.250 switch with a countdown; Log out in the Settings menu; Home's Connections card has the In and Out lines, and the CYD card shows link speed, cp0 power, uptime, resets and Wi-Fi drops.
- 0.14.1: Home: a Cap result from before a restart names no chip and offers no Sub-GHz; Connections tiles use the screen app's words; the Screen tabs editor lists CYD whenever cydscreen is installed; the CYD diagnostics card leaves out what a reply lacks; a failed link-local switch goes back.
- 0.14.2: Connections: the USB tile says Dev mode (cz.ps1 web) and the In line no longer lists a USB computer.
- 0.14.3: Home's cp0 drawing: You is under cp0, and a linked CYD is drawn above it (what it shows, touch, fps) with a line to the port it is on (Grove and its rate, USB, or dashed Wi-Fi); tap it for the CYD page.
- 0.14.4: Home's cp0 drawing: the CYD's line has its own lane, so it never runs along yours; a USB CYD on a socket no port names, or a Wi-Fi CYD while cp0's Wi-Fi is down, goes to cp0's top edge, its label beside the line.
- 0.14.5: Home: USB-C 2 in device mode says device mode, in the off colour (cp0 cannot tell a computer from a charger there), unless this browser comes in over it; a CYD showing nothing new says idle, not 0 fps.
- 0.15.0: Home: Connections first, Settings shortcuts, custom tabs saved on the JumpBox (`/api/ui/tabs`); JumpBox page: Wi-Fi and Bluetooth radio switches, a preferred Wi-Fi order with per-network Auto-join, preferred phones, auto-join switches (needs jumpbox 0.9.0).
- 0.15.1: CYD page: on a board with its own radios (the P4), Wi-Fi radio and Bluetooth radio switches under Settings and a Bluetooth scan card (name, MAC, signal, company id) (needs cydscreen 0.26.0).
- 0.15.2: Power page: **Shut down when the battery is critical** (on by default, at 2, 3 or 5 %, default 3): on battery at or below it for 2 minutes (3 checks), not in the first 2 minutes after boot, jbweb alerts and powers cp0 off through the root helper's new `poweroff` verb instead of letting a flat battery brown out in a reboot loop.
- 0.16.0: CYD page: a Cast card on a board with CAPS vnc (the P4, firmware 1.2.0): VNC sources the board finds, saved ones, host[:port] and password, Resume last, Stop, Turn Wi-Fi on (needs cydscreen 0.27.0). The password is sent once and never shown or logged.
- 0.16.0 (with cydscreen 0.27.0 and P4 firmware 1.2.2): a cast asking for its VNC password shows a password field (and Save, kept on the board with Always allow) beside Allow this time / Always allow / Deny; the password goes with the answer once, then the field is cleared; empty uses what was typed on the Cardputer.
- 0.16.0: Cast card: Accept casts on a board with CAPS vnc_listen (the P4 firmware 1.2.0; needs cydscreen 0.27.0): the switch (the PC or phone connects to the board's port 5500), a cast that is asking shown by name and address with Allow this time / Always allow / Deny, the devices allowed always with Forget and Forget all (matched by address and desktop name: a convenience, not a check of who it is). Names stay text. "Board Wi-Fi off" only when its Wi-Fi switch is off; a Cast row that needs a password puts its address in the form.
- 0.17.0: opens at `http://cp0.local` with no port (port 80 beside 8780, on the hotspot, Bluetooth and phone links only; the unit gets CAP_NET_BIND_SERVICE for it) and accepts that name, also on https 8443; JumpBox settings > Web address changes the name (jumpbox 0.10.0). The CYD page is now called CYD+. The Screen tabs list no longer offers the Mesh tab, gone from the screen app.

## Add-ons

A separate package can add modules: Python files under `/usr/lib/jbweb/jbweb/private/` and page scripts under
`/usr/lib/jbweb/static/private/`, plus Services rows (`/usr/lib/jbweb/svc-extra`). jbweb loads them at start when
they were built for this exact version, marks their pages **Private**, and shows its version as `<version> private`.
An add-on built for another version is skipped with a log line and jbweb runs without it. Nothing here needs one.

## Open it

- Hotspot: join the JumpBox Wi-Fi and open `http://10.77.0.1:8780`. The address is the hotspot gateway, so it follows jumpboxd's `subnet` setting (default `10.77.0.0/24`). jbweb listens on the gateway only while the hotspot is up; with it down, only the loopback address answers.
- Hotspot, secure: `https://10.77.0.1:8443`, needed for talking on the intercom (see HTTPS on the hotspot).
- On the device: `http://127.0.0.1:8780`.
- Over Tailscale: see below.

### HTTPS on the hotspot

Phone browsers only allow the microphone on a secure page, so jbweb also serves the same pages over https on port 8443: `https://10.77.0.1:8443` on the hotspot (the gateway follows `subnet`, like the http address). It listens on the same addresses as http, with the same login, CSRF, Host check and connection caps. A login over https gets a `Secure` cookie. The http page's intercom and login pages link to it.

- **Certificate:** jbweb makes its own at startup with `/usr/bin/openssl`: `/etc/jbweb/tls.key` (0600) and `/etc/jbweb/tls.crt`, an EC P-256 certificate valid for 825 days (the iOS limit), for the hotspot gateway, 127.0.0.1, `<hostname>` and `<hostname>.local`, name-constrained to exactly those. It is made anew when it is missing or unreadable, has less than 30 days left, or the hotspot subnet changed. If it can't be made or loaded, jbweb logs it and serves http only.
- **The first visit shows a warning,** because no browser knows this certificate. Tap Advanced → Proceed (Chrome, Android) or Show details → visit this website (Safari, iPhone). Or install the certificate once, and the warning goes away:
- **Trust this JumpBox:** the intercom page's link (or `/api/tls/cert`, no login needed) downloads `jumpbox-<hostname>.crt`.
  - **iPhone:** open the download, then Settings → General → VPN & Device Management → install the profile. Then Settings → General → About → Certificate Trust Settings and turn on full trust for it.
  - **Android:** Settings → Security → Encryption & credentials → Install a certificate → CA certificate, pick the file. (Menu names vary by maker.)
  - The certificate is its own CA (phones need that to trust it), and its name constraints let it vouch only for this JumpBox's addresses and names. Some phones ignore name constraints on user-installed roots, so keep `/etc/jbweb/tls.key` private (0600, user `jbweb`): with it, anyone could impersonate any site to such a phone. Remove the trust when you no longer use the JumpBox. A new certificate (subnet change, renewal, a jbweb update that changes it) must be installed again.
- **Tailscale is unchanged:** `https://<device>.ts.net` already has a real certificate.
- **Separate logins:** a login over the hotspot's https gets its own cookie (`jbw_st`, `Secure`); plain http keeps `jbw_s`. Browsers don't separate cookies by port, so the two names keep the https and http pages on the same address from shutting each other out. Each page logs in once, and logging out of one leaves the other logged in.

### Password

The login page says "via Tailscale" when it was opened through `tailscale serve` (see Tailscale below).

jbweb generates the first password itself on first run. Set your own on the Cardputer (Settings > "Web password", below) or with `jbweb passwd`.

- **On the Cardputer:** Settings > "Web password". Enter opens the editor, type the new password (you see the letters), Enter saves it. 8 to 63 characters, no spaces. The row shows the password set there until the screen app restarts. All web sessions are logged out. "Web address" above it is the URL to open on a phone on the hotspot.
- **In the browser:** Maintenance > "Web password": current password, new password twice. Other devices are logged out; this one stays logged in.
- To set one by hand (8 to 128 characters, asked for twice, never on the command line):

  ```
  sudo -u jbweb jbweb passwd
  ```

  Running it as root also works (file ownership is fixed for the service user). All sessions are logged out. The command also takes `--state`, `--etc`, `--run`, `--jumpbox-ctl`, `--port` and `--tls-port` before it; the defaults are right for the package.

## Pages

The bottom bar (a side bar on wide screens) has Home, OnSite (Camera, Listen and Talk), Links and More (plus a tab for an add-on module that asks for one), which lists every other page and, under All tools, every module that is on. Home shows cp0 and its ports (below, under Home's cp0), the hotspot with Turn on/off, the uplink, Tailscale and Ethernet, "Live right now" (an open shell, screen mirror, live camera or call; nothing streams until started), the Quick Launch tiles (Customize picks them; a module no tile covers always gets one) with their state, and the last five log entries. The gear on Home and on each module page opens its settings in a sheet. Every button that asks the device something stays busy (spinner, "Connecting…") until the answer, then confirms with a toast or shows the error under it.

**Screen tabs.** The JumpBox page's Screen tabs card sets which tabs the Cardputer's screen app shows and their order (arrows move, a tick shows or hides; Connections and Settings stay). Save sends the exact list to jumpboxd (`set tabs`) and the screen follows at once; CYD and Mesh are listed when present. Nothing saved means every tab.


| Page | What it does |
|---|---|
| Home | cp0's ports and links (Home's cp0, below); hotspot state, kept live by the JumpBox module's `jumpbox` events; the battery follows Device health's `health` samples; Live right now, tool tiles and Recent refresh every 15 s while Home is open. |
| JumpBox (`jumpbox`) | On/off, hotspot-only (hotspot on, routing off), the Wi-Fi join QR code, profiles add/delete/toggle, and the screen's settings: SSID, Wi-Fi password, subnet, internet passthrough, idle off, start on boot, VLANs over Tailscale. Where the internet comes from is the Set up page's uplink order. |
| Set up (`setup`) | The Connect wizard, More > Set up: scan the Cardputer's QR code to sign in once (no password), then one card per step: set the password (without the current one, once, within 10 minutes of that sign-in); Bluetooth (pair by comparing a 6-digit code, a test that a device joined this JumpBox's Bluetooth network (the page can't tell which device), the last refusal in plain words, and "use my phone's Bluetooth internet" for a phone that can share it; an iPhone can't join, so the step says so and is skipped); Wi-Fi (scan, add, test) and your phone's hotspot; Tailscale (its login QR code and link); the uplink order (move up and down, saved as jumpboxd's `uplink order`); auto-find (on, every N s, move to a better uplink while one is in use); a summary with one live test per link. A link says "works" only after its test passed on that page; before that it says "not tested". Trying the phone's hotspot or Bluetooth internet first says your phone will reconnect to the JumpBox hotspot in a few seconds, then waits for the page to come back. The steps done are kept on cp0, so the wizard opens where it was left. Finish sets jumpboxd's `setup_done`. This module can't be turned off: the sign-in and the busy signals below need it. |
| Tailscale (`tailscale`) | State and address; Log in (a QR code and link, https links only); Tailscale on/off, Exit node, Offer exit node, Accept routes, Accept DNS, Serve jbweb, Log out; the hostname (shown only); peers with Ping; VLANs over Tailscale with the routes it advertises (full masks, such as 255.255.255.0). Log out, Tailscale off, an exit node and, when you're viewing through serve, Serve off ask first. Without Tailscale it shows the install commands. |
| Reach (`reach`) | Ping or trace an IPv4 address via the uplink or a profile. One test at a time. |
| Device health (`health`) | Battery, temperature, load, CPU MHz, memory, zram and Wi-Fi signal graphs. Sample every 10 to 300 s (default 30). |
| Location (`location`) | Fix from gpsd on 127.0.0.1:2947, or "no fix". Update every 5 to 60 s (default 10). |
| Maintenance (`maint`) | Web password; backup and restore of the JumpBox settings and profiles; app updates from GitHub releases and by .deb upload (Maintenance and updates, below). Restore is refused while JumpBox is on. |
| Serial (`serial`) | Serial console on a USB adapter or the Grove UART, below. |
| USB passthrough (`usbip`) | Share a USB device with a PC over USB/IP, below. |
| Files (`files`) | Pi's home, camera photos, jbweb logs and USB drives in the browser and over WebDAV, below. |
| Backup server (`backups`) | SFTP and on-demand FTP for radio config backups (Cambium PTP 820), below. |
| Schedule | Timed actions, below. |
| Log | Action and alert log. |
| Power | Battery saver and device dials, below. |
| System | Memory, CPU and SD card; app versions and states; each module's settings; scripts, below. |
| Firewall | What can reach cp0 from where, below. |

A module can be switched off; a module that is off imports no code. Its memory is only freed after "Restart" on the Power page.

### Connect wizard and Bluetooth diagnostics

The wizard is the Set up module (always on). Its sign-in is the Cardputer's QR code (`setup token`, see Password
socket): 10 minutes, one use, no password. Version pairing: jbweb 0.12.0 needs jumpbox 0.6.0 (it relies on jumpboxd's uplink verbs,
the new settings and `phone` verbs, and sends `busy`).

When a phone won't pair, `bt diag` on the ctl socket (and `GET /api/bluetooth/diag`) shows the adapter, the pairing
window left, the last refused pairings and each paired device with `can_tether` (it offers Bluetooth internet). The
wizard shows each refusal in plain words:

| Reason | What the wizard says |
|---|---|
| `window closed` | the JumpBox wasn't discoverable: tap Make discoverable first |
| `another pairing pending` | another phone was pairing at the same time |
| `no code method` | your phone asked for a PIN; this JumpBox only pairs by comparing a 6-digit code |
| `timed out` | nobody confirmed the code in time |
| `rejected` | the code was rejected |

The firewall's `phone` zone (cp0's own Bluetooth tether `bnep*`, and wlan0 only while joined to the phone's hotspot)
shows on the Firewall page below with SSH (limited), jbweb 8780/8443 and mDNS; the `bluetooth` zone is `pan0` only.

### Firewall

System > Firewall (or the shield in the header: green protected, amber while FTP or USB/IP is open for a while, red when the guard isn't loaded). It reads jumpboxd's always-on firewall guard (`fw status`, jumpbox 0.3.6 or later), polling every 5 s while the page is visible:

- **Banner:** Protected (and how many new connections the guard dropped since it started), or why not.
- **Open right now:** a card per zone with its interfaces, address and drop count; a chip per service: green open ("SSH · limited": rate-limited, 6 new connections a minute, then the source is banned from every port for 15 min), amber open for a while ("FTP · 22 min left", "USB/IP · while shared"), grey closed or "off here". DHCP, DNS and mDNS on the hotspot are left to the technical details.
- **Quick controls:** the Backup server's FTP window (Open / Close now, the same start and stop as its page) and FTP over Tailscale (Allow / Off, the Backup server's setting).
- **Blocked for guessing:** banned addresses with the time left and Unblock (`fw unban`).
- **Confirm:** after jumpbox installs a new guard it arms a 5 min auto-revert. While armed, a red banner on top counts down ("Firewall change will undo itself in M:SS unless you confirm"), the header shield turns red and Home's Live strip says so: check you can still reach cp0, then Confirm (`fw confirm`). Unconfirmed, the change is undone and the guard stays off until `sudo jumpbox-fw arm`; the banner says so.
- **Recent:** failed SSH/SFTP logins, logged drops and bans, FTP and USB/IP openings and closings, backups received over FTP.
- **Show technical details:** the allow matrix (zone, service, port, state) and the drop counters.

jbweb checks the guard every 30 s even with no page open: 5 or more failed SSH logins from one address within 10 min, or a new ban, raise an alert (ntfy if set), at most once per address per 10 min. jumpboxd forgets openings and FTP over Tailscale on a reboot or upgrade, so jbweb sends them again while its FTP or a USB/IP share still runs. All parsing of jumpboxd's reply lives in `jbweb/fwstatus.py`.

### Power

| Setting | Range | Default |
|---|---|---|
| Battery saver | on/off | on |
| Start below, % | 5 to 50 | 25 |
| Slow polling by, x | 2 to 10 | 4 |
| Shut down when the battery is critical | on/off | on |
| Shut down at, % | 2, 3, 5 | 3 |
| Screen timeout, s | 30, 60, 120, 300, 0 (never) | 60 |
| Wi-Fi power save | on/off | on |
| CPU governor | powersave, ondemand, conservative | ondemand |

The last three are jumpboxd settings, applied through ctl. Wi-Fi power save only applies while the hotspot is off; jumpboxd stores the value and applies it later. The battery saver multiplies every module's polling interval while the battery is discharging below the threshold. The page also shows an estimated runtime. Critical battery: on battery (not charging, not full) at or below the shut-down level for 3 checks in a row spanning 2 minutes (a 0 % reading counts only with the battery under 3.3 V), jbweb logs it, sends a `battery_critical` alert (ntfy too, if set up) and powers cp0 off through the root helper's `poweroff` verb (checking the battery once more first; a failed attempt is logged and tried again at the next check), so a flat battery ends in a clean shutdown instead of a brown-out reboot loop. It never acts while the battery is unreadable, nor without /proc/uptime, nor in the first 2 minutes after boot (time to plug the charger in). Within 2 % of the level, the page says "cp0 will shut down at N% battery".

### System and scripts

Apps and versions: jbweb from its own `__version__`, the others from `dpkg-query -W` (jumpbox, meshprobe, lanprobe, linkprobe, tailscale) and their state from `systemctl is-active` (running, on demand for a socket-started service, app for the launcher apps, not installed). Read-only, cached 30 s.

Scripts are a fixed list; each asks first, runs once, shows its output below it and is logged (who, verb, exit code). One runs at a time.

| Script | What it runs |
|---|---|
| HDMI on until reboot | forces the HDMI connector on (`/sys/class/drm/card*-HDMI-A-*/status`), and `vcgencmd display_power 1` if present |
| Performance tune: status / apply / revert | `/usr/sbin/cp0-tune status`, `apply`, `revert` (reboot afterwards for gpu_mem and HDMI) |
| Memory report | the top processes by memory (`ps`, as jbweb) |
| Restart web hub | jbweb exits and systemd starts it again |
| Reboot cp0 | `systemctl reboot` |

jbweb has no root. For the root scripts it starts `jbweb-script@<verb>.service`, a oneshot unit running `/usr/lib/jbweb/jbweb-script <verb>` as root; the polkit rule lets user `jbweb` start that unit only for the five root verbs. The helper re-checks the verb, takes no other input, and leaves the output and exit code in `/run/jbweb-script/<verb>.out` and `.code` (root-owned, 0644) for jbweb to read.

Services: the same page switches back on what cp0-tune turns off (or off again), one row each, with its state (on, off, running but disabled, stopped, not installed). On is `systemctl enable --now`, off is `systemctl disable --now`, for every unit of the row; each change asks first and is logged (who, service, on/off, exit code). This does not touch cp0-tune's saved state: `cp0-tune status` keeps reporting, and `revert` still puts back what `apply` saved.

| Row | Units |
|---|---|
| HDMI desktop (needs HDMI on) | lightdm |
| Bluetooth | bluetooth |
| Bluetooth audio | bluealsa, bluealsa-aplay |
| NFS | rpcbind.socket, rpcbind, nfs-blkmap |
| Disk automount | udisks2 |
| Accounts service | accounts-daemon |
| RaspyJack | raspyjack-device, raspyjack-webui |
| Caddy | caddy |
| GPS | gpsd.socket, gpsd |
| ZeroClaw | zeroclaw (pi's user unit, through pi's user manager) |

The page sends only the row id; the units live in the root helper (`svc-<id>-on` / `svc-<id>-off` / `svc-status` verbs), and the polkit rule lists the same ids. An add-on package can add rows (`/usr/lib/jbweb/svc-extra`, one `<id> <unit>` per line, with its own polkit rule).

### Maintenance and updates

The Maintenance page has the web password, the JumpBox backup and restore, **Updates**, **App update** (the switch
and the .deb upload) and the update log.

#### Updates

jbweb looks for newer builds of the installed apps on this project's GitHub Releases page and installs one on tap.
Nothing installs by itself.

- **The check:** once a day (the first one at a random time 5 to 60 minutes after jbweb starts), and on **Check now**
  (at most once a minute). It reads the release list from `api.github.com` without an account, well under GitHub's 60
  anonymous requests an hour. It needs no password and downloads no deb. With no internet the daily check is skipped
  and tried again the next day. The card's line says what happened: "Checked 14:05 · 1 update", "up to date",
  "Offline", "GitHub rate limit, try after 15:00", "Token rejected or expired" or "Check failed".
- **What is offered:** for each installed app (`jumpbox`, `lanprobe`, `jbweb`, `cydscreen`, `terminal`), the newest
  release that is newer than what is installed, for cp0's architecture (`arm64`) or `all`. A release is tagged
  `<pkg>-v<version>` (for example `jbweb-v0.12.0`) and carries `<pkg>_<version>_<arch>.deb` and a `SHA256SUMS` file.
  Each row shows the installed and the new version and the first line of the release notes.
- **Notes** on a row mean it is listed but cannot be installed yet:
  - "No checksums: not offered": the release has no `SHA256SUMS`, or it has no line for this deb.
  - "Needs the add-on token": an add-on package (`<pkg>-private`) is installed for this app, and no token is set (see
    Add-on token). Installing the base alone would remove the add-on, so it is not offered.
  - "Waiting for the add-on build": the add-on release of the same version is not published yet.
  - "Release name not installable": a deb name with characters other than `a-z 0-9 . _ -` (as `+` or `~`).
- **Install:** needs **Allow app updates** (App update, below) and the web password again (asked once, valid 5
  minutes; asked again for every install). jbweb downloads the deb (and its add-on when one is installed) into
  `/var/lib/jbweb/upload`, at most 8 MB each, and checks each against the release's `SHA256SUMS` and its package name
  and version. A mismatch, a missing line, a short download or a file over 8 MB stops the install, and every downloaded
  file is deleted. Then the root helper installs them in one `apt-get` run, the same helper as a .deb upload, and the
  card follows the update log. Once the helper is done, jbweb checks again, so the list shows what is left.
- **The hotspot restarts** when the install includes `jumpbox`: the page asks first, and a phone on the hotspot may
  have to join it again. When jbweb itself is updated, the page loses jbweb for a few seconds and comes back on its own.
  An install with an add-on also names the add-on source in that question.
- **A base and its add-on go together:** with an add-on installed, the base is offered only together with the add-on
  of the same version, and both are installed in the same apt run, `jumpbox` before `jbweb`. apt runs with
  `--no-remove`, so it never removes a package to make room.

#### Add-ons: token and source

Add-on packages come from a private add-ons repo (its releases are tagged `<pkg>-private-v<version>`). Reading it needs
a GitHub token, set once on the Maintenance page:

1. On GitHub, create a fine-grained personal access token with access to that one repo only, permission **Contents:
   Read-only**, and an expiry date.
2. On the Maintenance page, under Updates > **Add-ons**, paste it into "New add-on token" and tap **Set**. It asks for
   the web password again, then tests the token with one request to the add-ons repo before saving it.
3. The card then shows "Add-on token: set, ends <date>" (the expiry GitHub reports). The token is never shown again.

- **Add-on source** (`owner/name`) is the repo the token reads. The default is the project's add-ons repo, used only
  when a token is set. **Change** sets another one; it asks for the web password again, because its debs are installed
  as root, and then checks again.
- The token is stored in `/var/lib/jbweb/github-token` (mode 0600, user `jbweb`), sent only to `api.github.com` and to
  the add-ons repo's downloads, and never in a log line, the page's status, an error text or a config backup.
- **Remove** deletes it. Add-on updates then stop, and a base whose add-on is installed shows "needs the add-on token".
- A token that expired or was revoked shows "Token rejected or expired": create a new one and set it again.

#### App update and the update log

**Allow app updates** is off by default, because the install runs as root. Turning it on needs the web password again.
With it on, you can also upload a .deb (8 MB at most) of one of the apps above and install it. The **Update log** shows
the last lines of `/var/log/jbweb-update.log`. How the root helper checks what it installs is under Security notes.

### Schedules

Local time. There is no polling: one timer runs to the next due time. "When" is `daily HH:MM`, `weekdays HH:MM` or `every N min` (N 1 to 1440). Actions come from a fixed list:

`jumpbox on`, `jumpbox off`, `jumpbox ap on`, `jumpbox ap off`, `jumpbox routing on`, `jumpbox routing off`, `jumpbox hotspot-only` and `report export`.

`jumpbox hotspot-only` sends `ap on`, then `routing off`: the same lines as the JumpBox page's hotspot-only button. If `ap on` fails, `routing off` is not sent and the error is logged. "Quiet hours" adds a pair: `jumpbox off` at the start and `jumpbox on` at the end. Battery and uplink are not scheduled checks, because the alert rules below evaluate them every 60 s.

A run woken more than 2 minutes late (suspend, clock jump) is skipped and logged as skipped.

### Alerts and ntfy

Built-in rules: battery below N % while discharging (default 15), no uplink for N minutes while the hotspot or routing is on (default 10), and hotspot idle auto-off. Modules can add rules. Each rule fires at most once per 10 minutes. Every alert goes to every target: the dashboard, the log and, if ntfy is enabled, the ntfy topic. This release cannot send a single rule to a single target.

Settings: `battery_pct` (1 to 99), `uplink_min` (1 to 1440), `ntfy_enabled`, `ntfy_url` (must be `https://...`, e.g. `https://ntfy.sh/<your-secret-topic>`) and an optional `ntfy_token` (sent as a Bearer header, never followed across a redirect). The push goes out over the device's uplink, so it needs internet.

### Jobs

Start a job (a site visit), add notes as you work, end it, and download an HTML report (`job-<n>.html`).

### Camera

Needs the CM0 camera and `rpicam-apps`. jbweb runs `rpicam-vid` or `rpicam-still` only while it is needed, and shows "Camera in use by another app" if something else holds the camera.

| Mode | What it does and costs |
|---|---|
| Snapshot | One still at the Snapshot resolution (default 1640x1232, about 60 KB). About 2 s. The page can hold that picture for 2 minutes, so Save stores what you are looking at. |
| Live | A live picture while a page is open (max 2 viewers; stops after the Live timeout, default 5 min, and when the last viewer leaves). **Start takes about 8 s** ("Starting camera... (about 8 s)"). H.264 from the camera's hardware encoder when the page can decode it (below), else MJPEG. H.264 at the defaults (640x360, 10 fps, at most 1000 kbit/s) is at most about 1 Mbit/s per viewer, with a keyframe every second; frames per second go up to 30 and the bitrate cap is 100 to 4000 kbit/s. MJPEG is encoded on the CM0's CPU: it runs at most 10 fps (whatever Live frames per second says above that) and in practice about 2 fps, about 0.5 Mbit/s per viewer at 2 fps and quality 60. The capture tool uses about 60 MB of RAM. Nothing runs when nobody watches. On a slow or stalling link (OT wireless) jbweb lets at most about one frame per viewer wait unsent: MJPEG skips the frames made meanwhile; H.264 skips that frame and every following one up to the next keyframe (at most about a second), then resumes with it, so after a stall the picture is current, never a replay. The status line shows the codec, the frames per second actually delivered, and "Stalled N s" when no frame has got through for 2 s or more. If the stream drops (a viewer stalled 15 s is cut off to free the camera), the page shows "Reconnecting…" and retries every 3 s until it works, Stop, leaving the page, or the Live timeout. |
| Timelapse | One still every N minutes (1 to 60, default 15), saved as photos. Runs with no page open. Off by default. |
| Motion | Watches a tiny 160x120 greyscale stream (the capture tool uses about 60 MB RAM while watching; detector CPU on the device is not measured yet). On motion it saves a still (tag `motion`, linked to the open job) and sends an alert, at most once per cooldown (1 to 60 min, default 10). Motion inside the cooldown is ignored unless "Save all motion photos" is on, which saves those stills too (no alert). Off by default. |

- **H.264 live needs** a secure page (https: the hotspot address over https, or Tailscale) and a browser with WebCodecs (Chrome or Edge, Safari 16.4 or later, Firefox 130 or later on a computer) or, without it, Media Source with H.264 in MP4 (Firefox for Android): the status line then says "H.264 (MSE)". Media Source plays from a small buffer: when more than 0.8 s is waiting (a burst after a stall) the page jumps to 0.15 s before the newest frame, and it keeps only the last 10 s. Otherwise, or with Live codec set to `mjpeg`, the page uses MJPEG and the status line says why ("MJPEG: open the https address for H.264" or "MJPEG: this browser can't play H.264 live"). The camera runs one live stream for everyone: the first viewer sets the codec. A page that can decode H.264 joins a running MJPEG stream as MJPEG; a page that can't gets "Live is H.264 for another viewer: this browser can't show it" (and keeps retrying) until that viewer stops. While Live runs in H.264 there is no JPEG to hand out, so Save and Timelapse answer "Live view (H.264) is using the camera" (Snapshot stops Live first, as before).
- **Listen:** the **Listen** button next to Live plays the Cardputer's mic on the page, with or without Live, one way (to talk back use the Intercom). It needs the Intercom module and works on http and https, in any browser with Web Audio (no WebCodecs needed). It is an intercom call with the site's mic only, so the site always knows exactly as for a call: the Cardputer plays the chime before its mic starts, beeps every 30 s and shows the red AUDIO LINE OPEN bar and its call screen (Esc there ends the listen, Enter mutes its mic). It uses the intercom's audio quality, mic gain and max call length; it gets "Line busy" during a call, and a call (or the site's Call) gets "Line busy" during a listen. It stops on Stop listening, when the page is hidden or left; a brief drop reconnects within 10 s. The log has "listen started by <address>" and "listen by <address> ended after <N>s: <reason>". Sound and picture travel separately and can be up to about 0.25 s apart.
- **Remote viewing:** use Tailscale (section above). Live over the hotspot works, but there is no other remote path.
- **Camera app on the Cardputer:** the camera has one owner. Turn off Live and Motion (and close the Camera page) before using the Cardputer's Camera app. If Motion finds the camera busy, it retries every 60 s. Live keeps retrying every 3 s and shows "Camera in use by another app: retrying"; it picks up once the Camera app is closed (or press Stop live).
- **Attach photo to ntfy** is off by default: ntfy topics may be public, so anyone who learns the topic could see your photos. Turn it on only with a private, hard-to-guess topic or an access token.
- **Storage:** photos live in `/var/lib/jbweb/camera/<day>/` (0700). The cap is 50 to 1000 MB (default 200); the oldest photos are deleted first. When less than 256 MB of disk is free, the oldest photos over the cap are deleted first; if it is still under 256 MB, the photo is not saved and an alert is raised.
- **Battery saver:** the Camera module is heavy, so the battery saver pauses it (Live, Timelapse and Motion stop) until the saver ends.
- **Jobs:** photos saved while a job runs (your Save presses and motion photos; timelapse photos are not linked to jobs) are listed in its report, with links that work when the report is opened from the page. They are not embedded.

### Intercom

Two-way audio between this page and the Cardputer, for talking to whoever is at the site. Either end can call:

- **You call the site:** Intercom page, **Call site**. The line opens at once; hold **Hold to talk** to speak (push-to-talk), or tick **Open line** for hands-free when the site has echo cancel. **Hang up** ends it.
- **The site calls you:** on the Cardputer, JumpBox, Status, **Call**, Enter. Your phone gets an ntfy alert ("<SSID> is calling"); tap it, then **Answer**. Unanswered calls end after the ring timeout (default 60 s).
- **Cardputer mic mute:** you always hear the site, but the person there can mute their end: on the Cardputer's call screen, Enter switches its mic between Talking and Muted (push-to-talk at the site). While muted the page shows "Cardputer mic muted". Calls start with the mic open unless the **Cardputer mic at call start** setting says muted.
- **Talking needs https:** phone browsers only allow the microphone on a secure page, so talk over the hotspot at `https://10.77.0.1:8443` (see HTTPS on the hotspot) or through Tailscale (`https://<device>.ts.net`). Over the hotspot's `http://10.77.0.1:8780` the page listens only and links to the https page and the certificate.
- **The site always knows:** when the line opens the Cardputer plays a chime, then a beep every 30 s, at 60 % volume or louder whatever the volume setting, and the JumpBox app shows a red **AUDIO LINE OPEN** bar. This can't be turned off; if the chime can't play, the call is refused. Nothing is recorded.
- **Settings:** audio quality (16 kHz, the default, about 256 kbit/s each way; pick 8 kHz mu-law, about 64 kbit/s, on cellular), speaker volume, mic gain (the ceiling of the device mic's automatic level control), ring timeout, max call length (a forgotten call ends), open line allowed, Cardputer mic at call start (open, the default, or muted). The ntfy alert's tap-to-open link is the **Intercom link** you set, else the Tailscale address you last opened jbweb from.
- **How it works:** a small helper, `jbweb-audio`, runs as user `pi` (systemd user service) next to PipeWire and connects to jbweb's `/run/jbweb/audio` (only uid `pi` is accepted). It runs `pw-play` only during a call and `pw-record` only once the chime has played (nothing said before it is sent), loads PipeWire echo cancel per call only when the page can talk and open line is allowed (with webrtc's noise suppression and gain control off, which chop speech), and changes only the call's own volume, never the Cardputer's other sound. Muted, it keeps sending 20 ms frames of silence so the page's buffer stays fed (helper command `mute <0|1>`; each call starts unmuted). A listen opens with `open <rate> 0 <vol> <gain> mic`: no `pw-play` stream and no echo cancel, only the mic (after the chime) and the tones. The page's playout buffer starts at 150 ms and grows by 150 ms on each underrun up to 2 s (bursty OT wireless stalls for seconds), shrinking again after clean playback. A page that drops reconnects to the same call within 10 s; jbweb pings the page every 5 s and treats 15 s of silence as a drop.
- **Link test:** when audio comes in bursts or calls drop, **Link test (60 s)** (shown while idle) checks the Wi-Fi path between the phone and the Cardputer on its own, with no audio and no helper. For 60 s jbweb sends a small frame every 20 ms (about the rate of call audio) over a WebSocket and the page echoes each one at once. The site reports the round trip (avg/p95/max), the longest stretch with no echo, and how many echo gaps passed 200 ms and 1 s; the page reports frames received against expected, its own longest arrival gap, its gaps over 200 ms and 1 s, and when the 1 s gaps happened (seconds into the test). A healthy link shows nothing missing, a round trip of tens of ms and no gap over 1 s; gaps of a second or more on both sides mean the Wi-Fi itself stalls (power saving, interference, roaming), so the audio code is not to blame. Both sides' figures go into the jbweb log as one `link test:` line. Only one test runs at a time, never during a call (calls get "Line busy" while it runs).

### Shell

A login shell as `pi` on the Cardputer, in the browser (xterm.js 5.3.0, served by jbweb from `static/vendor/xterm/`, MIT licence kept there, so it works offline). Full-screen programs work (`top`, `nano`); `sudo` asks for pi's password as on any login. Any logged-in jbweb user may open one.

- **Page:** the terminal fills the page; the status line says `connected`, `reconnecting…` or `ended: <reason>`; **New session** ends the shell and starts another. A row of keys for phones: Esc, Tab, Ctrl (then a letter: Ctrl+C is Ctrl, c) and the arrows. Leaving the page ends the shell.
- **Limits:** at most 2 shells at once (a third gets 409 and the page says so). A shell with no typing for **End a shell after no typing for (min)** (setting `idle_min`, default 30) ends.
- **Jittery links:** when the connection drops the shell keeps running for 60 s, holding up to 256 KB of its newest output; the page reconnects every 2 s with the session token and gets what it missed. After 60 s, on `exit`, or when the helper stops, the shell ends.
- **Never secret:** each shell is logged (`web shell opened from <addr>`, `web shell closed after <N>s: <reason>`; the address is the phone's, through `tailscale serve` too), and the JumpBox screen shows an amber **WEB SHELL OPEN** bar on every tab while one is open (`remote status` on the password socket).
- **How it works:** jbweb runs no shell and has no sudo. A small helper, `jbweb-shell`, runs as user `pi` (systemd user service, enabled like `jbweb-audio`) and connects to jbweb's `/run/jbweb/shell` (only uid `pi` is accepted); per session it runs `bash -l` in a PTY in pi's home with `TERM=xterm-256color` at the page's size. If jbweb restarts, every shell is hung up and the helper reconnects. Helper frames both ways: `[type 1 byte][session id u8][length u16 BE][payload]`; jbweb sends `O` open `"<cols> <rows>"`, `I` keystrokes, `R` resize `"<cols> <rows>"`, `K` hang up; the helper sends `H` hello `"shell 1"` (first, session 0), `D` output, `X` ended `"<reason>"`. The helper unit is not sandboxed on purpose: it runs pi's shells, and sudo needs setuid.
- **CSP note:** xterm's DOM renderer writes its colours and cell sizes into `<style>` elements, which jbweb's `style-src 'self'` blocks; the page copies them into a constructed stylesheet (CSSOM, which CSP allows). 24-bit colour cells (an inline `style` attribute) still fall back to the default colour.

### Screen

The Cardputer's display, live in the browser, whichever app is on it (JumpBox, LanProbe, LinkProbe), and its keys pressed from there. Any logged-in jbweb user may watch; one at a time may take control.

- **Page:** the 320x170 screen scaled up with crisp pixels; the status line says `watching`, `you have control` or `watching; another viewer has control`. **Take control** / **Release control**; with control, a keypad (Esc, Tab, arrows, Bksp, Enter; press and release follow the finger, so holding Esc quits the app as on the device) and, after clicking the screen, typing on the keyboard press the Cardputer's keys. The arrows send F/X/Z/C, which is what the Cardputer's own arrow keys send. A dropped connection comes back every 2 s and asks for control again if it had it.
- **Apps mode (jbweb 0.8.0):** a **cp0 / CYD** selector next to Take control shows the CYD's screen; the keys then go to the app open on the CYD (through cydscreen's `top-key`), not to cp0's keyboard. Outside Apps mode there is no selector.
- **Limits:** at most 2 viewers (a third gets 409). Keys at most 50 events/s per controller (more are dropped). The browser's auto-repeat is not sent.
- **Jittery links:** jbweb reads the framebuffer about 5 times a second while anyone watches and sends a frame only when the screen changed. As in the camera's live view only about 16 KB may wait unsent per viewer: on a stalled link the frames made meanwhile are skipped and the newest is sent when it comes back.
- **Never secret:** each viewer is logged (`screen viewer from <addr>`), and so is control (`remote control taken by <addr>`, `remote control released by <addr> after <N>s`); the JumpBox screen shows an amber **REMOTE CONTROL** bar on every tab while anyone has control (`control` in `remote status`). LanProbe and LinkProbe draw no bar; the log still records it. Keys held when control ends (dropped page, released) are released.
- **How it works:** jbweb reads the LCD's framebuffer (`/proc/fb`'s st7789 entry, else fb0; geometry from `/sys/class/graphics/fbN/`, RGB565 only) with the `video` group it already has. Keys go through a virtual keyboard jbweb creates at module start on `/dev/uinput`, named `jbweb-remote-keys`, sending the same evdev codes as the built-in keyboard (Shift for capitals and `!@#…`). The package's udev rule (`60-jbweb-uinput.rules`) gives group `jbweb` rw on `/dev/uinput`, and `modules-load.d/jbweb-uinput.conf` loads `uinput` at boot. The apps (shared `plat_fbdev.c`) open the device named `jbweb-remote-keys` too, looking for it every 2 s while it is missing (jbweb may start later or restart), and treat its keys exactly like the built-in keyboard's. Without uinput the page can still watch; Take control says the device is missing.

### Home's cp0 (was the I/O page)

The Cardputer's Ports tab on the web, drawn as cp0 itself. **Connectivity** shows how this browser reaches cp0 (the zone jbweb sees the request on, your address, cp0's address on that interface, the round trip, and the services the firewall lets in there) with a line from "You" to that port, and the ports around the drawing: RJ45, USB-A, HDMI, USB-C 2 (power), Wi-Fi (hotspot, uplink, Tailscale) and USB-C 1, with Bluetooth and the battery below. **I/O & Buses** shows Grove, the audio jack, the camera, I2C1, the USB hub and the SD card, the EXT 14-pin map (the JP3 header, greyed while `ext_5v_out` is off) and the Grove wires for its mode. Tap a port, tile, chip or pin for the **inspector**: jumpboxd's detail lines (an address/prefix shows as the address and a full dotted mask), and the actions. Read-only from jumpboxd's `ports` and `port <name>` (GET `/api/io`); **Scan I2C** on Grove in I2C mode runs jumpboxd's `grove scan` (POST `/api/io/grove_scan`). A USB-serial adapter's port has **Open console** (the Serial page with that port picked; Console lists every serial port), a shareable USB device **Share over USB/IP**, a USB drive **Open files** and **Eject** (the Files module's eject), USB-A, USB-C 1 and the Cap **Replug**, Ethernet **Backup server**, the camera **Turn camera off/on** (`/api/devctl/camera`). Home reads every 5 s while it is visible and stops when hidden.

The **Cap** port also says which Cap is attached and when it was last detected (GET `/api/io/cap`). **Detect** (POST `/api/io/cap_detect`, root helper verb `cap-detect`) switches `ext_5v_out` on for about a second (every EXT signal goes through level translators fed by it, so nothing on a Cap answers before), asks each SPI chip select for a CC1101 (PARTNUM 0x00, VERSION 0x14/0x04/0x03/0x17), an ST25R3916 (IC identity) or an SX1262 (its LoRa sync word register), puts the 5 V back as it was and writes the result to `/var/lib/jbweb-cap/cap`, which jumpbox 0.3.8's Ports tab shows too. The 5 V is never left on just to show the card. Detect is refused while a Sub-GHz tool has the radio. A CC1101 Cap gets **Open Sub-GHz**.

### Serial

A serial console in the browser, in the same xterm terminal as the shell.

- **Ports:** USB-serial adapters (`ttyUSB*`, `ttyACM*`) named by the socket they are on (jumpboxd's hub port table, mirrored in `jbweb/usbmap.py`), and the Grove UART (`/dev/ttyS0`) with its mode. While Grove is in I2C mode (`grove_fun` on) its row says so and it won't open.
- **Settings, kept per port** (the sliders button): baud (1200 to 921600, or a custom rate from 50 to 4000000 through Linux termios2), data bits 5-8, parity none/even/odd, stop bits 1 or 2, flow control none, RTS/CTS or XON/XOFF, what Enter sends (CR, LF or CR LF), local echo. An open port takes a change at once.
- **Connect** opens the port (nothing is open before). **Send Break**. **Save to log** captures what the port sends (and the local echo) to `/var/lib/jbweb/serial/<port>-<date>-<time>.log`, at most 4 MB each, the newest 20 kept, listed under Session logs with Download and Delete.
- **One page per port:** jbweb opens the tty exclusively (`TIOCEXCL`); a second page gets 409 "Port in use".
- **Jittery links:** a dropped page has 60 s to come back with its token, as the shell; the port stays open meanwhile and keeps up to 256 KB of its newest output. An adapter pulled out ends the session ("the port went away").
- **Never secret:** each session is logged (`serial <port> on <socket> opened from <addr> (<baud> baud)`, `serial ... closed after <N>s: <reason>`).
- **How it works:** jbweb opens the tty itself with termios in raw mode; `jbwebd.service` adds group `dialout` (the ttys are root:dialout 0660). The WebSocket `/api/m/serial/ws?port=<id>` (or `?resume=<token>`) speaks the shell's frames: 0x00 + JSON control (page: `{"break": true}`, `{"log": true|false}`, `{"end": true}`; site: `{"token", "port", "label", "log"}`, `{"log"}`, `{"ended"}`), 0x01 + bytes. POST `configure` `{port, baud, data, parity, stop, flow, ending, echo}`, POST `delete_log` `{name}`, GET `log?name=`.
- **Device test (no adapter needed):** put Grove in UART mode (`grove_fun` off, the default), short the Grove cable's yellow (TX) and white (RX) wires, open Serial, pick Grove UART, Connect and type: every character comes back. With local echo on you see each one twice.

### USB passthrough

Share a USB device plugged into the Cardputer with a PC, which then uses it as if it were plugged in there (USB/IP).

- **Page:** the USB devices by socket with vendor:product, name and driver, **Share** (asks first) and **Stop sharing**. A shared device shows whether a PC is attached and when the share stops, plus the attach commands with **Copy**: Windows `usbip attach -r <host> -b <busid>`, Linux `sudo modprobe vhci-hcd && sudo usbip attach -r <host> -b <busid>`, where host is how you reached the page (`cp0.<tailnet>.ts.net` through Tailscale, the hotspot gateway `10.77.0.1` on the hotspot).
- **Never offered:** the internal GL852G hub (1-1, 05e3:0610), the SR9900A Ethernet on hub port 1 (1-1.1, 0fe6:9900) and any hub; sharing those would cut cp0 off. jbweb refuses them, and the root helper refuses them again from its own list.
- **Idle:** a share stops after **Stop sharing after no PC attached for (min)** (`idle_min`, default 60), counted from the share or from the last time a PC was seen attached (the kernel's `usbip_status`, read every 30 s). A device unplugged while shared closes its share.
- **Never secret:** each share is logged with who, which device and how long; the Cardputer shows a **USB SHARED** bar while anything is shared (`usb` in `remote status`; the screen side is jumpbox 0.3.5).
- **How it works:** Share starts `jbweb-script@usb-share-<busid>.service` through polkit. The root helper re-checks the bus id (`^[0-9]+-[0-9.]+$`, no other character), that the device exists in `/sys/bus/usb/devices` and is not on its deny list, loads `usbip-host`, runs `usbip bind -b <busid>` and starts `jbweb-usbipd.service` (`usbipd`, never enabled). `usb-unshare-<busid>` runs `usbip unbind` and stops usbipd when nothing is left shared. `modules-load.d/jbweb-usbip.conf` loads `usbip-host` at boot. Turning the module off stops every share. Shares do not survive a reboot; after a jbweb restart they are found in sysfs and their clocks start again.
- **Security model:** usbipd has no authentication: whoever reaches TCP 3240 while a device is shared can attach it. Two layers keep it off the LAN. **Always:** `jbweb-usbipd.service` has `IPAddressDeny=any` and `IPAddressAllow=localhost 100.64.0.0/10 fd7a:115c:a1e0::/48` (loopback and Tailscale), and before each share the root helper writes the drop-in `/run/systemd/system/jbweb-usbipd.service.d/50-hotspot.conf` with `IPAddressAllow=<hotspot subnet>`, from jumpboxd's `get subnet` (its default `10.77.0.0/24` when jumpboxd is down), checked to be a private RFC 1918 range of /16 or smaller. The helper refuses to share ("can't restrict USB/IP to Tailscale/hotspot on this kernel") unless cgroup v2 is mounted, the kernel has `CONFIG_CGROUP_BPF=y` (`/proc/config.gz` or `/boot/config-<release>`) and systemd reports the unit's `IPAddressDeny`. **While the hotspot or routing is on:** jumpboxd's firewall (jumpbox >= 0.3.5) also drops 3240 on anything but `lo`, `tailscale0` and `ap0`; with both off jumpboxd loads no ruleset at all, which is why the unit filter exists. Nothing listens while nothing is shared, a share needs a jbweb login, and the idle stop ends a forgotten share. While shared, the device is gone from cp0.
- **Not with Files:** a USB drive with a partition mounted by the Files page can't be shared (unmount or Eject it first), and a drive shared over USB/IP can't be mounted. jbweb and the root helper both check, each way.

#### usbip-win2 on the PC (Windows)

1. Install usbip-win2 from its GitHub releases (the signed installer). It adds the `usbip` command and its virtual USB host controller driver; it may ask for a reboot.
2. Reach cp0: be on the tailnet (Tailscale) or join the JumpBox hotspot.
3. In jbweb, Share the device and copy the Windows command; run it in an admin terminal, e.g. `usbip attach -r cp0.<tailnet>.ts.net -b 1-1.2`. The device appears in Device Manager.
4. `usbip port` lists what is attached; `usbip detach -p <port>` gives it back. Then Stop sharing in jbweb (or let the idle stop do it).

On Linux: `sudo apt install usbip` (Debian; `linux-tools` elsewhere), then the Linux command from the page.

### Sub-GHz

For M5Stack's **Cap CC1101** (CC1101 sub-GHz transceiver + ST25R3916 NFC, three RP-SMA antennas: 315, 433 and 868/915 MHz). Module `subghz`, marked heavy (the battery saver pauses it). One tool at a time, because there is one radio. Starting a tool powers the Cap (`cap-on`); it goes off after **idle_min** (default 5) minutes with no tool, on **Power off the Cap**, or when the module stops. The radio loop runs in one worker thread, polls the chip over SPI and sends the page at most 20 updates a second; the charts draw only while the page is visible.

How the Cap sits on cp0 (from M5Stack's schematic SCH_Cap_CC1101 V0.3 mapped onto cp0's EXT header): CC1101 CS on **CE1** (`/dev/spidev0.1`), ST25R3916 CS on **CE2** (G22, `/dev/spidev0.2`, needs `dtoverlay=spi0-spidev2-gpio22-overlay` in `/boot/firmware/config.txt` and a reboot: until then NFC says so), NFC IRQ on G23, POWER_EN on G26 (pulled up on the Cap: left alone), CC1101 GDO0 on G15 and the band switch's RF_SW0 on G14: these are the EXT/Grove **UART** pins. RF_SW1 is the CC1101's GDO2, set over SPI. With the UART idle (TX high) the 433 and 868/915 MHz paths work as they are; the 315 MHz path needs G14 low (`cap-sw0-low`, put back by `cap-sw0-uart` or `cap-off`). So Sub-GHz refuses to start while the Serial console has ttyS0 open, and Grove UART traffic during a Sub-GHz run would switch the antenna path. GDO0 is not used (left high-Z): everything is polled.

- **Spectrum**: sweeps a preset (902-928, 433.05-434.79, 868-870 MHz) or a custom range inside one CC1101 range (300-348, 387-464, 779-928 MHz), RSSI per step (step 5 kHz-5 MHz, dwell 1-50 ms, at most 600 steps): current, peak hold, average, a waterfall, and the three quietest channels. Receive only.
- **Monitor**: one frequency; each burst above the threshold is logged with start, length and peak RSSI (raw OOK mode), or with LQI and CRC (packet mode, range-test link format). Live RSSI, **Record bursts** (raw samples at 20 kbaud, up to 2 s each, last 20 kept: **your recordings**), optional ntfy alert, **Export CSV**.
- **Sensors** (receive only): raw OOK at 433 MHz with the RX FIFO used as a 50 µs sampler (no GDO pin), decoding EV1527/PT2262-style fixed codes and door/window contacts ("fixed-code remote: id X"), Nexus-compatible temperature/humidity and Acurite 592TXR; FSK packet mode at 868.3 or 915 MHz for Fine Offset WH24/WH65B weather stations. That is all it decodes; the page lists it. Device type, ID, values, RSSI and last seen.
- **Range**: CC1101 to CC1101. Packet: 4 preamble bytes, sync D391, length byte 12, then `'R' 'T'`, version 1, flags, session (u16 BE), sequence (u32 BE), tx dBm (i8), 0, and CC1101 CRC-16. Link profiles 1.2k 2-FSK, 4.8k 2-FSK, 38.4k GFSK, 4.8k OOK. **Beacon** sends numbered packets (a transmit: same guard as below, airtime counted); **Listen** shows received, lost, RSSI and LQI per packet. Another Cardputer or an M5 device with the same Cap and the same profile is the partner.
- **Transmit**: a carrier, test packets or a raw OOK replay of one of your recordings, on a frequency you choose, for N seconds. Every transmit goes through the guard: inside the region's band table only, at or below its power, at most 10 s, within its duty cycle per hour, confirmed in the page, and logged (time, who, frequency, power, seconds, what). There is no continuous transmit, no jamming, no brute-force or code-sweep and no rolling-code feature, and replay only takes recordings this cp0 made.
- **NFC**: read a tag's UID, type and NDEF records; write a text or URL record, or an **asset tag** (a link to this cp0's jbweb plus the device name), after a confirm. NFC Forum Type 2 tags only (NTAG21x, Ultralight).

Settings: **region** (AE, EU, US), **idle_min**, **cs** (auto, CE1, CE2).

| Region | Where cp0 may transmit |
|---|---|
| AE (default), EU | 433.05-434.79 MHz at up to 10 mW (10 dBm), 10% duty; 868.0-868.6 MHz at up to 25 mW (the Cap tops out at 10 dBm), 1% duty |
| US | 902-928 MHz at up to 1 mW (0 dBm) |

**Legal note.** Receiving is fine almost everywhere. Transmitting is regulated: the AE/EU rows follow the UAE TDRA short-range-device rules and CEPT ERC/REC 70-03 for non-specific SRDs, the US row FCC Part 15.249. The limits are radiated power (e.r.p.), not the chip's conducted output, so an antenna with gain can take you over; the guard caps the conducted setting and cannot measure what leaves the antenna. 915 MHz is not a licence-free band in the UAE or Europe. You are responsible for what you transmit: use the band table for your actual location, keep tests short, and replay only signals from your own devices.

### Files

The Cardputer's files from a phone or PC: the **Files** page, and a **WebDAV** file server on the same address and login.

- **Places** (the picker at the top), and nothing outside them:
  - **Home (pi):** `/home/pi`, read-write. Every operation runs as user pi through the `jbweb-files` helper (below); files you make are pi's.
  - **Camera photos:** `/var/lib/jbweb/camera`, read-only (delete photos on the Camera page).
  - **jbweb logs:** `/var/lib/jbweb/serial`, the serial console's session logs, read-only.
  - **Backups (radios):** `/srv/backups/files`, the backup server's folder (below), read-write, by jbweb itself through group `jbbackup`.
  - **USB drives:** each partition of each USB drive, named by socket, e.g. "USB-A: SanDisk 3.2Gen1 31 GB" (plus the label when a drive has several). Opening one mounts it **read-only** at `/media/jbweb/<label>` (or `<dev>` when there is no label or two drives share one), `nosuid,nodev,noexec`, files owned by pi. **Make writable** (asks first) remounts it read-write. **Eject** (asks first) writes everything out, unmounts every partition and removes the drive, which can then be pulled. A drive nobody used for **Unmount a USB drive after no use for (min)** (`idle_min`, default 15) is unmounted (logged as `idle`); one with a file still open stays and is tried again a minute later. Formats: FAT (vfat), exFAT and ext4 read-write; NTFS read-only (kernel `ntfs3`). An ext4 drive keeps its own file owners, so pi may only read what its permissions allow. cp0's own SD card is never offered. The P4 board's microSD card, with the board's SD card setting on **cp0 drive**, is a USB drive like any other (its name has "P4 microSD" in it); eject it before changing that setting.
- **Page:** breadcrumbs; a list with an icon by type, size and modified time, folders first; image thumbnails (a JPEG's built-in EXIF thumbnail, or a small image itself, else the icon). Tap a file for **Download** and, where the place is writable, **Rename** and **Delete** (asks first; a folder goes with everything in it). **Upload** takes several files and shows each one's progress; each is streamed to the drive 64 KB at a time (cp0 has about 200 MB free, so nothing is ever held whole in memory), refused over **Largest upload (MB)** (`upload_max_mb`, default 2048) or when it won't fit, and never replaces a file of the same name. **New folder**. A read-only place shows no write actions. The place list refreshes every 10 s while the page is visible; the folder list when you act or press refresh.
- **Paths:** every path is checked on both sides of the helper with the same code (`jbweb/fileops.py`): relative to its place, no `..`, no absolute path, and after resolving symlinks still inside the place (a link that leads out is neither listed nor opened). Files from a USB stick are never run as a page in jbweb's address: they are sent with a sandboxing Content-Security-Policy, and HTML, SVG, XML, JavaScript and CSS as plain text.
- **Never secret:** every upload, delete, rename, new folder, mount, make-writable, unmount and eject, and every WebDAV write (PUT, DELETE, MKCOL, MOVE, COPY), is logged (kind `files`) with who (`web`, `dav` or `jbweb`) and the client's address; refusals too.
- **How it works:** jbweb runs sandboxed as its own user and can't read pi's home. `jbweb-files` (`/usr/lib/jbweb/jbweb-files`, a pi user service enabled for every user like the shell's helper) connects to `/run/jbweb/files`; jbweb accepts only uid pi there (`SO_PEERCRED`). jbweb sends a place id and a relative path, never a path to a place: the helper knows its own places (pi's home, and a USB drive only while it is mounted under `/media/jbweb`). For reading and writing the helper opens the file as pi and passes jbweb the open file descriptor, so file data never goes through the helper; an upload goes to a hidden temp file beside its target, renamed into place at the end and removed on failure. Mounting goes through the root helper: `jbweb-script@usb-mount-<dev>`, `usb-mountrw-<dev>`, `usb-umount-<dev>`, `usb-eject-<disk>` through polkit, `dev` matching `sd[a-z]` plus a partition number; the helper re-checks it, checks the block device's sysfs path runs through a USB bus (never `mmcblk`), reads the format with `blkid`, refuses a drive shared over USB/IP or mounted anywhere but `/media/jbweb`, and mounts with `uid=`/`gid=` pi (`umask=022`) for FAT, exFAT and NTFS.
- API: GET `/api/m/files/status` (`{roots, helper, upload_max_mb, dav}`), GET `list?root=&path=` (`{entries: [{name, dir, size, mtime}], free, truncated, writable}`), GET `get?root=&path=[&dl=1]` (Range), GET `thumb?root=&path=`, POST `upload?root=&path=&name=` (the raw file as the body, Content-Length), POST `mkdir` `{root, path, name}`, `rename` `{root, path, name}`, `delete` `{root, path}`, `mount`/`writable`/`unmount`/`eject` `{root}`.

#### WebDAV

`/dav/<place>/` on jbweb's own address and port: `home`, `photos`, `logs` and `usb-<dev>` (e.g. `usb-sda1`; opening it mounts the drive as above). `/dav/` lists them. Same places, same read-only rules, same log. Turn it off with **WebDAV file server at /dav/** (`dav`) in the Files settings.

- **Login:** HTTP Basic, user name `jbweb`, password the web password. DAV clients can't keep jbweb's session cookie, so they send the password with every request; jbweb checks it once (scrypt) and then trusts it for 10 minutes in memory (a keyed hash, not the password), and forgets it when the password changes. Failed logins are limited like the web login (5 a minute per client, then 429). Basic is refused (403, without asking for a password) on plain http from the hotspot: use https. Loopback is allowed, because that is how `tailscale serve` (which ends TLS with a real certificate) and the device itself connect. The Host check applies.
- **Why the web password:** one password to remember and change; a separate one would be a second secret to manage for the same person. The trade-off: a PC or phone that saved it for WebDAV holds the full jbweb password. If that matters, turn WebDAV off.
- **Methods:** OPTIONS, PROPFIND (Depth 0 or 1; infinity is refused), GET and HEAD with one byte range, PUT (streamed, chunked or with a length, the same upload cap), DELETE, MKCOL, MOVE and COPY inside one place (between places: download and upload), PROPPATCH (only the modified time is kept; Windows' other `Win32*` properties are answered OK and dropped), LOCK and UNLOCK. **Locks are fake:** Windows writes only to a server that has them, so LOCK hands out a token and locks nothing. Two clients writing one file at once are not stopped.
- **Windows:** File Explorer > This PC > **Map network drive**, folder `https://cp0.example-tailnet.ts.net/dav/home` (your Tailscale name; `/dav/usb-sda1` for a drive), tick **Connect using different credentials**, then user `jbweb` and the web password. Windows' WebClient service sends Basic only over https by default (`BasicAuthLevel` 1), which is what jbweb wants; use the Tailscale address, because WebClient won't accept the hotspot's self-made certificate. WebClient refuses files over 50 MB by default: to fetch bigger ones, raise `HKLM\SYSTEM\CurrentControlSet\Services\WebClient\Parameters\FileSizeLimitInBytes` (e.g. to 4294967295) and restart the WebClient service.
- **Android:** a file manager with WebDAV, e.g. Material Files (Add storage > WebDAV), Solid Explorer or X-plore: host `cp0.example-tailnet.ts.net`, https, path `/dav/home`, user `jbweb`, the web password. On the hotspot, `https://10.77.0.1:8443/dav/home` works in apps that accept the JumpBox certificate (install it first, see HTTPS on the hotspot).
- **iPhone:** the built-in Files app's Connect to Server speaks only SMB, so use an app with WebDAV that shows up as a Files location or browses itself, e.g. Documents by Readdle or FE File Explorer: `https://cp0.example-tailnet.ts.net/dav/home`, user `jbweb`, the web password.
- **Linux/macOS:** any WebDAV client, e.g. `rclone` or `cadaver`, or the desktop's file manager (`davs://cp0.example-tailnet.ts.net/dav/home`).

### Cambium PTP 820 backups

The 820s push their configuration to a file server and pull it back to restore (the same mechanism carries software
upgrade files). cp0 is that server: the **Backup server** page (More, or **Backup server** on Home's Ethernet inspector).

- **Once:** on the page, **Set password** (8-64 printable ASCII characters; with your jbweb password in the same sheet). There is no default password: SFTP and FTP both refuse until one is set.
- **On the radio**, Platform > Configuration > Configuration Management, backup (or restore) to a server, type what
  the page's **Type this into the PTP 820** card shows (each value has a Copy button):

  | Field | SFTP (always on) | FTP (on demand) |
  |---|---|---|
  | Protocol | SFTP | FTP |
  | Server IP | cp0's address on the radio's network: Ethernet (`eth0`), the VLAN interface, or the hotspot gateway `10.77.0.1`. Type the radio's IP into the page to have it pick the one on that subnet. | same |
  | Port | 2222 (from the hotspot or Tailscale, 22 also works) | 21 (passive data ports 50000-50009) |
  | User | `jbbackup` | `jbbackup` |
  | Password | the backup password | the backup password |
  | Path | `/` | `/` |
  | File name | e.g. `<site>-<date>.cfg` (the page suggests one; the site name is a setting) | same |

- **The path is relative** to the backup account's folder, not a path on the Cardputer: `/` means the folder itself,
  `old` a subfolder named old. Never type `/srv/backups/files`: the radio is locked inside the folder and that path
  does not exist there.
- **FTP:** press **Start FTP** first. It turns itself off after 30 minutes (**Turn FTP off after**, 5-240), and on
  jbweb's side the unit can't run longer than 4 hours. It answers only on the gear side: the eth0, VLAN and hotspot
  subnets as they are when it starts, never the Wi-Fi uplink, and Tailscale only with **Allow FTP over Tailscale**.
  Start it again after changing addresses. Plain FTP sends the password in clear: prefer SFTP when the radio's
  software has it.
- **Backups** lists what the radios left (newest first) with Download, Rename and Delete; the same folder is the
  **Backups** place on the Files page and in WebDAV (`/dav/backups/`). **FTP activity** shows the FTP server's log:
  every login (and refusal), upload, download and delete.
- **SFTP port:** 2222 is jumpbox's `cp0-sftp.service` (jumpbox 0.3.6 or later), an sshd for `jbbackup` only, so a
  radio never talks to the sshd pi logs in on. The main sshd on 22 also takes `jbbackup` (the Match block below); the
  page offers it only as the alternative from the hotspot or Tailscale.
- **JumpBox firewall:** jumpboxd's always-on guard admits SFTP (2222 and 22, rate limited) on Ethernet, the VLANs, the
  hotspot and Tailscale, and FTP only while it is on (see Firewall).
- **How it works:** the package makes the system user `jbbackup` (no login shell, home `/srv/backups`, root-owned
  0755 as sshd's chroot requires) and `/srv/backups/files` (setgid 2770, group `jbbackup`, which `jbweb` joins), and
  installs `/etc/ssh/sshd_config.d/50-jbweb-backup.conf`: `Match User jbbackup` with `ChrootDirectory /srv/backups`,
  `ForceCommand internal-sftp -d /files -u 0002`, `PasswordAuthentication yes`, no forwarding, no TTY, closed by
  `Match all` so nothing else in sshd's config changes. postinst runs `sshd -t` first and reloads ssh only if it
  passes; if sshd rejects the config, the drop-in is renamed `.disabled` (no SFTP) so pi's ssh still starts. Set
  password writes the password to `/run/jbweb/backup-pass` (0600, jbweb's) and starts the root helper's
  `backup-passwd`, which checks the file is jbweb's own 0600 file, deletes it, runs `chpasswd` for `jbbackup` only
  (the password on stdin), and writes the FTP server's scrypt copy `/etc/jbweb-ftp.hash` (root 0600, handed to the
  FTP unit by `LoadCredential=`). `ftp-start` / `ftp-start-ts` refuse without that hash or without cgroup BPF, write
  `/run/systemd/system/jbweb-ftp.service.d/50-allow.conf` (`IPAddressAllow=` the eth0, `eth0.<vlan>` and `ap0`
  subnets that overlap no other interface's, plus `100.64.0.0/10` for Tailscale) on top of the unit's
  `IPAddressDeny=any`, and restart `jbweb-ftp.service`; `ftp-stop` stops it. The FTP server (`jbweb-ftp`, Python
  stdlib, user `jbbackup`, `CAP_NET_BIND_SERVICE` only) speaks USER, PASS, SYST, FEAT, OPTS UTF8, NOOP, TYPE, MODE,
  STRU, PWD, CWD, CDUP, MKD, RMD, PASV, EPSV, PORT/EPRT (only to the client's own address), LIST (`ls -l` style),
  NLST, SIZE, MDTM, RETR, STOR (to a temp file renamed into place), DELE and QUIT; refuses anonymous and every user
  but `jbbackup`; drops a client after 3 wrong passwords; keeps every path inside the folder (`..` stops at its top,
  a symlink leading out is refused); answers PASV with the address the radio connected to; logs to
  `/var/log/jbweb-backup/ftp.log`. SFTP logins are in the system journal (sshd), not on the page.
- **Remove and purge:** remove stops FTP, locks the `jbbackup` account and deletes the FTP hash (the sshd drop-in is a
  conffile and stays, keeping the account SFTP-only). Purge deletes the account and the drop-in; the backups in
  `/srv/backups` stay (a reinstall gives them back to the new account).
- API: GET `/api/m/backups/status` (`{password_set, user, path, sftp_port, ftp: {on, left_s, port, pasv, tailscale,
  minutes}, addresses: [{ifname, addr, prefix, kind, vlan}], site, suggest, files, files_err, activity}`), POST
  `ftp_start`, `ftp_stop`, `password` `{pw}` (needs a recent password re-entry, never logged); settings `ftp_minutes`,
  `ftp_tailscale`, `site`.

### Links (Cambium)

The Links tab. Everything is read-only except one setting, the radio's color code. Needs jumpbox 0.3.10 for the
169.254 address and the Cardputer's Alignment view; with an older jumpboxd, 169.254.1.1 can't be reached and the
rest works.

- **Saved credentials** (gear, or Edit): named radio sets (web UI username and password, SNMP v2c read
  community, the factory one is `Canopy`, an optional write community only for the color code, SNMPv3 user/auth/priv
  stored for later: polling uses v2c). Kept in `/etc/jbweb/links-creds.json`, mode 0600, owner jbweb; the page only
  sees "set ✓" and when each was last used; secrets never reach the log. Saving needs your jbweb password again.
- **Direct radio**: Find radio asks jumpboxd for 169.254.1.250/16 on eth0 (removed by the kernel after 30 min, never
  saved), then tries SNMP on eth0's ARP neighbours, eth0's gateway and 169.254.1.1. Read shows the radio: name, model,
  AP or SM, firmware, MAC, link state and AP, color code (and the SM's extra ones, and the AP's), frequency, transmit
  and receive power, SNR, every IP with its full mask and the gateway.
- **Alignment**: Start polls the SM about 5 times a second (2-10, a setting) for receive power, SNR V/H, jitter and the
  session state. Big dBm, a bar from -95 to -45 dBm with the 3 s peak, best so far, a 30 s trend; tick "Beep on this
  phone" (pitch rises with signal) or "Beep on the Cardputer" (cp0's speaker through jbweb-audio; needs the Intercom
  module on, quiet during a call). On the Cardputer press **A**: the same numbers full screen (Enter start/stop, B beep,
  Esc close); a poll started on the web opens it there. The poll stops 20 s after no page or Cardputer is watching.
- **Color code**: enter 0-254, Preview reads the radio again and says exactly what changes ("Color code 12 → 27 on SM
  Tower3-SM7: the SM will re-register (and may reboot)") and what drops (an SM whose AP doesn't use the new code; every
  SM of an AP). Apply asks again, needs your jbweb password and the set's write community, refuses if the code changed
  since the preview, then: backs up the radio's configuration subtrees over SNMP to
  `/srv/backups/files/cambium/pmp450_<mac>_<time>.json` (Files > Backups; `/var/lib/jbweb/cambium-backups` without the
  backup server), sets `colorCode`, reads it back, sends reboot-if-required (untick to skip), and logs who, what, the
  backup and the read back. Nothing else on the radio is writable from jbweb.

Research behind it (Nov 2026):
- PMP 450 SNMP (WHISP-SM-MIB, WHISP-BOX-MIBV2, https://support.cambiumnetworks.com/framed/onlinetools/content.WHISP-SM-MIB.html
  and content.WHISP-BOX-MIBV2-MIB.html; https://mibs.observium.org/mib/WHISP-SM-MIB/): sessionStatus .1.3.6.1.4.1.161.19.3.2.2.1,
  jitter .2.2.3, radioDbm .2.2.8, registeredToAp .2.2.9, radioDbmInt .2.2.21, radioTxPwr .2.2.23, currentColorCode .2.2.65,
  currentChanFreq .2.2.67, signalToNoiseRatioSMVertical .2.2.95, ...Horizontal .2.2.106, radioDbmHorizontal/Vertical
  .2.2.117/.118, colorCode2-10 .2.1.97-.113 (0-254); colorCode .1.3.6.1.4.1.161.19.3.3.2.2, whispBoxSoftwareVer .3.1.1,
  whispBoxEsn (MAC) .3.1.3, boxDeviceType .3.1.6, rebootIfRequired .3.3.4 (saveFlash is deprecated). MIBs differ by
  release; values come as numbers or text and are read either way.
- Factory address 169.254.1.1, admin with no password; a laptop on 169.254.x.x, not .0.0 or .1.1
  (https://community.cambiumnetworks.com/t/default-ip-address-after-configuration-of-pmp-450/39729,
  https://community.cambiumnetworks.com/t/guidelines-for-initial-setting-up-the-pmp450-radios-in-the-lab/64680).

## Tailscale

jbweb does not install Tailscale. Install it on cp0 yourself (the page shows these lines while it is missing):

```
curl -fsSL https://tailscale.com/install.sh | sh
sudo tailscale up
```

From then on the Tailscale page does the rest: **Log in** shows a QR code and link (scan it with a phone that is on your tailnet account), the switches and the exit node are there, and **Serve jbweb** turns on `tailscale serve` for you. Open the address the Serve row shows (this JumpBox's MagicDNS name, `https://<device>.<tailnet>.ts.net/`) from any device on your tailnet. If you switch Serve off from a page you opened through it, jbweb asks first, because the page then stops loading. Picking an exit node asks first too; the JumpBox keeps LAN access through it (`--exit-node-allow-lan-access`), so the hotspot, this page and the Ethernet/VLAN hosts stay reachable, and an offline peer is refused. The hostname is shown only: no page or screen changes it (jumpboxd's `ts hostname` is there for scripts). jbweb does the work through jumpboxd's `ts` verbs (see the JumpBox README), so the screen's Tailscale tab and this page do the same things. Note: the serve and login command lines (`tailscale serve --bg 8780`, `--https=443 off`, `login --timeout=300s`) still need checking on the device. Serve connects to jbweb from 127.0.0.1, which the firewall allows. jbweb ignores Tailscale identity headers, so you still log in with the web password. It only uses the proxy's forwarded address for rate limiting, and marks the cookie `Secure` when the proxy says https. The login page shows "via Tailscale" when the request came from 127.0.0.1 with `X-Forwarded-For` and a `*.ts.net` Host.

**Known chip limit (CYW43439):** while the hotspot runs, connections from the home or office LAN to `wlan0` stop being delivered after about a minute. Do not plan on reaching jbweb from the station LAN. Use the hotspot or Tailscale. Details: [JumpBox README](../jumpbox/README.md). Port 8780 is also firewalled off `wlan0` on purpose (below).

## Security notes

- **Login:** one password, scrypt-hashed in `/etc/jbweb/password` (0600). Only one password check runs at a time, because each takes 16 MB. While four more are waiting, further logins get 429 at once. Sessions last 12 h (sliding), kept server-side. The cookie is `HttpOnly`, `SameSite=Strict`.
- **Requests:** the `Host` header must be `127.0.0.1`, `localhost`, the hotspot gateway or `*.ts.net` (DNS-rebinding defence). Every POST except login needs the CSRF header `X-JBW-CSRF`. Login and re-auth are limited to 5 tries per minute per client. Bodies, connections and event clients are capped.
- **Port guard:** jumpboxd adds the nft rule `tcp dport { 8780, 8443 } iifname != { "lo", "ap0" } drop` (8443 since this release; 0.2.0 guarded 8780 only). Ports 8780 and 8443 are reachable only from the device itself and the hotspot, never from `wlan0`, Ethernet or a VLAN.
- **App update is root, so it is off by default.** Turning it on in Maintenance needs the password again (valid 5 minutes), and so does every upload (limit 8 MB) and every install from Updates. jbweb saves the .deb in `/var/lib/jbweb/upload` and starts `jbweb-update@<file>.deb.service` through a polkit rule that lets user `jbweb` start only that unit pattern. An install from Updates writes `set-<id>.list` there, naming 1 to 6 debs, and starts `jbweb-update@set-<id>.service`. The root helper `/usr/lib/jbweb/jbweb-update` re-checks every name, owner and size, copies each file to a root-owned temp dir, reads its package name and version, and installs **only `jumpbox`, `lanprobe`, `jbweb`, `cydscreen` and `terminal` packages**, plus `<pkg>-private` only in a set with `<pkg>` at the same version, with one `apt-get install --no-remove`. Anything else is refused. It never uses the network and never reads the add-on token: it installs what jbweb downloaded and checked. The uploads and the list are always deleted. The polkit rule stays active while updates are switched off; the switch gates jbweb's upload and install routes.
- **Add-on token:** `/var/lib/jbweb/github-token`, 0600, user `jbweb`; sent only to `api.github.com` (never on a redirect to another host); never in the status, the log, an error or a backup. See Maintenance and updates.
- **USB passthrough:** a root verb with a variable part. polkit allows `jbweb-script@usb-(share|unshare)-<digits>-<digits and dots>.service` only; the helper rejects any other character (no newline, space, `;`, `/` or `$`), checks the device is present and is not the internal hub, the Ethernet adapter or any hub, nor a drive the Files page mounted, and only then runs `usbip`. usbipd's TCP 3240 is reachable only from loopback, Tailscale and the hotspot subnet by the unit's own IP filter (always), and on tailscale0 and ap0 only by jumpboxd's firewall (while the hotspot or routing is on), and only while something is shared (see USB passthrough).
- **USB drives:** the other root verbs with a variable part. polkit allows `usb-(mount|mountrw|umount)-sd[a-z][0-9]*` and `usb-eject-sd[a-z]` only; the helper re-checks the name (no other character), that the block device is on USB (never the SD card), and mounts only under `/media/jbweb`, `nosuid,nodev,noexec`, never a drive shared over USB/IP. It unmounts only what it mounted there.
- **Files and WebDAV:** jbweb reaches pi's home and USB drives only through the pi user helper `jbweb-files`, which accepts a place id and a checked relative path, never an absolute path or `..`, and refuses symlinks that lead out of the place. WebDAV takes HTTP Basic only over https or loopback; see Files.
- **Serial:** jbwebd has group `dialout`, so any logged-in user can open the serial ports. jbweb opens only the ports it lists, by name, never a path from the page.
- **Scripts are a fixed allow-list.** The page sends only a verb name; jbweb refuses any other name, wants `confirm: true` and the CSRF token, and starts `jbweb-script@<verb>.service` for the root ones (hdmi-on, tune-status, tune-apply, tune-revert, reboot), which is all the polkit rule allows. No arguments, no shell, no path from the page reaches the helper. Anyone logged in can reboot the device, change its tune or switch the listed services; that is the same trust as the web shell.
- **Update log:** `/var/log/jbweb-update.log` (written by root, readable by jbweb). Maintenance shows the last lines.
- **Sandbox:** `jbwebd` runs as `jbweb` with no capabilities, `NoNewPrivileges`, a read-only system, private `/tmp`, and `MemoryMax=128M` (the camera's capture tool needs about 60 MB while Live runs). The budget target is 35 MB RSS for jbweb itself with all release-1 modules on. The unit adds the `video` group so jbweb can open the camera devices. The unit sets `MALLOC_ARENA_MAX=2` and `MALLOC_MMAP_THRESHOLD_=131072` so that glibc gives scrypt's buffers back to the system.
- **Password socket:** `/run/jbweb/ctl` (group `jumpbox`, one line per connection, at most 200 bytes) takes `pw set <password>` (8 to 128 characters, no control characters; replies `OK set` or `ERR <reason>`, and logs out every session), `pw show-once` and `pw regenerate`. The screen app's "Web password" row uses `pw set`. The intercom adds `call ring` (`OK ringing` or `ERR busy`/`ERR intercom off`), `call hangup` (replies `OK` at once; the line closes behind it), `call status` (`OK <state> <seconds> <volume> <mute> <link> [result]`, volume being the call volume the screen starts from, mute `1` while the Cardputer's mic is muted, else `0`, link `<age>,<got>,<heard>` while connected, else `-`: seconds since the page was last heard from, % of the last second's audio the page reports receiving (`-1` if none was sent) and audio frames received from the page in that second), `call volume <0-100>` and `call mute <0|1>` (`OK`, or `ERR` when no call is connected). `remote status` answers `OK <names>` of the remote uses open now (`shell` while a web shell is open, including one waiting for its page to come back; `control` while someone drives the screen mirror's keys; `usb` while a USB device is shared), or `OK -`; the screen draws a bar for each. With the Set up module on, `setup token` answers `OK <token>`: a one-time sign-in for `http://<hotspot gateway>:8780/setup?t=<token>` (the Cardputer's QR code), good for 10 minutes and one use, a new one replacing the old. jbweb keeps only its hash, in memory, and never logs it; the log says `setup: signed in from <addr>` or `setup: bad token from <addr>`, and a bad, used or expired token gets the login page. Sign-ins count toward the login limit (5 a minute from one address, then 429). `setup progress` answers `OK <steps done>` (a comma list of `link,password,bluetooth,wifi,tailscale,order,autofind`, or `-`). While a web shell, the screen mirror, a file transfer or any page is open, jbweb tells jumpboxd every 30 s (`busy shell|screen|files|page 60`), so its idle check doesn't count the JumpBox as unused.

## API

JSON under `/api`. Everything except `/api/ping`, `/api/tls/cert` and `/api/login` needs a session. POST needs the CSRF header.

| Method + path | Purpose |
|---|---|
| GET `/api/ping` | Liveness, no login: `{"ok": true, "version": "0.2.0"}`, plus `"via": "tailscale"` through `tailscale serve`. |
| GET `/api/tls/cert` | The https certificate, no login (it is public): `application/x-x509-ca-cert`, downloaded as `jumpbox-<hostname>.crt`. 404 when there is none. |
| GET `/api/status` | The jbweb `version`, jumpboxd status (the `jumpbox` event fields below without the module's extras; `service` is `up`, `down` or `error`) and `battery` (percent or `null`). |
| GET `/api/io` | Home's cp0 ports: `{"ports": [{name, st, sum, det}]}` from jumpboxd's `ports` and `port <name>` (st 0 off, 1 busy, 2 up, 3 fault or in use); 503 when jumpboxd is down. |
| POST `/api/io/grove_scan` | jumpboxd's `grove scan` (Grove in I2C mode only; 409 with jumpboxd's reason otherwise). |
| GET `/api/io/cap`; POST `/api/io/cap_detect` | The Cap card: `{"cap": {name, time, ce1, ce2, nfc} or null, "power": 0\|1\|null, "busy"}`; Detect (409 while Sub-GHz has the radio, 502 with the helper's reason). |
| GET `/api/m/subghz/{status,data,bursts.csv}`; POST `/api/m/subghz/{start,stop,power_off,tx_check,rec_delete,nfc_read,nfc_write}` | Sub-GHz: `start` takes `{"tool": sweep\|monitor\|sensors\|range\|tx, ...}`; a transmit (tx, range beacon) needs `"confirm": true` and passes the guard, else 403 `{"err", "refused": true}`; 409 while another tool runs. |
| GET `/api/events` | Server-sent events (max 8 clients). |
| POST `/api/login`, `/api/logout`, `/api/reauth` | Session handling; re-auth for elevated actions. |
| POST `/api/password` | Change the web password: `{"current", "new"}`. `new` is 8 to 128 characters, no control characters (400 with the reason). A wrong `current` is 403 and counts toward the re-auth rate limit. Every other session is logged out; the caller stays logged in. `{"ok": true}`. |
| GET `/api/session` | Current CSRF token. |
| GET `/api/m/intercom/ws` | Intercom WebSocket (RFC 6455; the CSRF token rides as subprotocol `jbw.<token>`). Binary messages: `0x00` + JSON control (`{"call":"start","talk":true|false}`, `{"answer":true,"talk":true|false}` (talk: a secure page with the mic granted), `{"resume":"<token>"}`, `{"hangup":true}`, `{"listen":true}` (the Camera page's Listen: the site's mic only, audio from the page ignored); replies `{"state","token","aec","rate","site_muted"}`, `{"state":"ended","reason"}` or `{"err"}`), `0x01` + 20 ms of audio (mu-law at 8 kHz, s16le at 16 kHz). Every 100 ms the page sends a heartbeat `0x04` + the audio frames it has received this call (u32 BE), which keeps a phone's Wi-Fi awake; once a second while connected the site sends `0x00` + `{"link":{"got","heard","age"}}` (as in `call status`). |
| GET `/api/m/intercom/linktest` | Link test WebSocket (same auth and `jbw.<token>` subprotocol; 409 during a call or another test). The site sends `0x02` + seq (u32 BE) + its ms (u32 BE) + 400 bytes every 20 ms for 60 s; the page echoes `0x03` + seq. Then `0x00` + `{"summary":{"sent","echoed","rtt_avg","rtt_p95","rtt_max","longest_silence_ms","gaps_200","gaps_1000"}}`; the page answers `0x00` + `{"report":{...}}` and closes. |
| GET `/api/m/shell/ws` | Shell WebSocket (same auth, Host check and `jbw.<token>` subprotocol as the intercom; 409 with 2 shells open, 503 without the helper). Binary messages: `0x00` + JSON control, `0x01` + terminal bytes. The page sends `{"size":[cols,rows]}` first and on every resize, `0x01` keystrokes (at most 4 KB a message) and `{"end":true}`; the site sends `{"token"}` once open, `0x01` output and `{"ended":"<reason>"}`. `?resume=<token>` reattaches a dropped page within 60 s and sends the output held meanwhile; an unknown or expired token gets `{"ended":"that session is over"}`. Pings every 5 s; 15 s of silence is a drop. |
| GET `/api/m/shell/status` | `{"sessions", "max", "helper"}`. |
| GET `/api/m/screen/ws` | Screen mirror WebSocket (same auth, Host check and `jbw.<token>` subprotocol; 409 with 2 viewers, 503 without a readable RGB565 framebuffer). Binary messages: `0x00` + JSON control, `0x01` + zlib(RGB565 little-endian, rows of `w` pixels). The site sends `{"size":[w,h],"control","keys","apps","screen":"cp0"\|"cyd"}` first (`apps` is true in Apps mode: the page then offers the selector), `{"control":"you"\|"other"\|null}` when it changes (`{"control","err"}` when taking it fails), `{"size","screen","keys","control"[,"err"]}` when the screen shown changes, and a frame whenever the screen changed. The page sends `{"control":true\|false}`, `{"screen":"cp0"\|"cyd"}` (refused with `err` outside Apps mode or while another viewer has control) and, with control, `{"key":"<KeyboardEvent.key>","down":bool}` (single characters of the built-in keyboard, `Enter`, `Escape`, `Tab`, `Backspace`, `ArrowUp`/`Down`/`Left`/`Right`; unknown names are ignored). Pings every 5 s; 15 s of silence is a drop. |
| GET `/api/m/screen/status` | `{"viewers", "max", "keys", "control"}`. |
| GET `/api/m/intercom/status` | `{"state": idle\|ringing_site\|ringing_user\|connected, "seconds", "helper", "aec", "rate", "link", "site_muted", "listen", "result"?}` (`listen` true while the line is a Camera page listen). An SSE `intercom` event carries `site_muted` whenever it changes. |
| POST `/api/m/intercom/link` | `{"url"}`: the ring alert's tap-to-open link (https only, or empty). |
| GET `/api/modules` | Module list and state. |
| POST `/api/modules/<id>/enabled` | Switch a module on or off. |
| GET `/api/m/<id>/status` | Module status. |
| GET, POST `/api/m/<id>/settings` | Module settings (modules that have any). |
| GET `/api/m/<id>/hist` | History (modules that keep it). |
| POST `/api/m/jumpbox/{on,off,hotspot-only,profile-add,profile-del,profile-toggle}` | JumpBox actions. |
| POST `/api/m/jumpbox/wifi` | The hotspot's SSID, password and Wi-Fi join string for the QR code: `{"ssid", "psk", "join"}`. Not written to the action log. |
| POST `/api/m/jumpbox/{radio,wifi-order,wifi-auto,autojoin,bt-pref}` | `radio` `{radio: wifi\|bt, on}`; `wifi-order` `{ssids}` (refused when the ctl line would be too long); `wifi-auto` `{ssid, on}`; `autojoin` `{wifi?, bt?}` sets those auto-join switches and returns the state; `bt-pref` `{list: [{mac, auto}]}` (no list: just read). |
| GET, POST `/api/ui/tabs` | The Home custom tabs, kept by jbweb so every browser sees them. |
| GET `/api/m/tailscale/state` | `{"installed", "state", "addr", "tailnet", "login_url" (https only, else null), "err", "hostname", "exit_node", "offer_exit", "accept_routes", "accept_dns" (true, false or null when unknown), "serve", "dns_name" (this JumpBox's MagicDNS name, or null), "peers": [{name, addr, online, exit_capable}], "vlans_over_ts", "routes": [{profile, net, mask}]}` from jumpboxd's `ts`, `ts info` and `status`; `routes` has the static profiles' networks with full masks, only while VLANs over Tailscale is on. |
| POST `/api/m/tailscale/{login,up,down,logout}` | Tailscale actions. `down` and `logout` need `{"confirm": true}`, else 409 `{"err", "confirm": <the question>}`. |
| POST `/api/m/tailscale/{offer_exit,accept_routes,accept_dns,serve}` | `{"on": true\|false}`. Turning `serve` off through serve itself also needs `"confirm": true`. |
| POST `/api/m/tailscale/exit`, `/api/m/tailscale/ping`, `/api/m/tailscale/vlans` | `{"peer": <name or 100.x address>\|"off"}` (a peer needs `"confirm": true`, else 409 with the question; jumpboxd refuses an offline one, 400); ping `{"peer"}` returns `{"ms", "path": "direct"\|"relay", "via"}`; `{"on": true\|false}` for VLANs over Tailscale. A set waits for tailscale, up to 10 s; 409 while another action runs. |
| POST `/api/m/reach/run`, `/api/m/reach/get` | Start a ping or trace; fetch its output. |
| GET `/api/m/maint/backup` | Download settings and profiles. |
| POST `/api/m/maint/{restore,update_enabled,update}` | Restore; enable updates (re-auth); upload a .deb (re-auth, updates enabled). |
| GET `/api/m/maint/status` | `{"update_enabled", "log", "updates": {"state": null\|"ok"\|"offline"\|"rate_limited"\|"token_rejected"\|"error", "error", "reset", "checked_at", "checking", "offers": [{"pkg", "current", "new", "changes", "note", "pkgs"}], "addons_repo", "token": {"set", "expires"}}}` (never the token). |
| POST `/api/m/maint/{update_check,update_token,update_source,update_install}` | Check now (409 while one runs, 429 within a minute of the last); `{"token"}` sets the add-on token after one test request, `{"token": null}` removes it (re-auth); `{"repo"}` sets the add-on source, `owner/name` (re-auth); `{"pkg"}` installs that offer (re-auth, updates enabled, after a check). |
| GET `/api/power`; POST `/api/power/settings`, `/api/restart` | Power page; restart jbweb (systemd brings it back). |
| GET `/api/sched`; POST `/api/sched`, `/api/sched/{update,delete,quiet}` | Schedules. |
| GET, POST `/api/alerts` | Alert settings and recent alerts. |
| GET `/api/jobs`; POST `/api/jobs/{start,end,note}`; GET `/api/jobs/<id>/report` | Job log and HTML report. |
| GET `/api/m/camera/live`, `/api/m/camera/snapshot.jpg`, `/api/m/camera/photo?day=&name=` | Camera: multipart MJPEG stream (404 if the module is off, 409 if busy, 2 viewers, or Live runs in H.264); a fresh JPEG still; a saved photo. |
| GET `/api/m/camera/live.ws` (WebSocket, CSRF token as the `jbw.<csrf>` subprotocol) | Camera live in H.264: binary messages, `0x00` + JSON control (first `{"codec", "width", "height", "fps"}`), `0x01`, flags (bit 0 keyframe), timestamp ms (u32 big-endian), one access unit (Annex-B, SPS/PPS with each keyframe). With `?fmt=fmp4` (Media Source), the same frames as fragmented MP4: the control message also has `"mime"`, then `0x02` + init segment (before the first keyframe, before the keyframe after every skip, and when SPS/PPS change) and `0x03` + one moof+mdat per frame (90 kHz decode times counting frames, continuous across skips). 403 without the subprotocol; 409 if busy, 2 viewers, Live runs in MJPEG, or Live codec is `mjpeg`. |
| POST `/api/m/camera/{snapshot,photos,days,delete}` | Camera: save a photo (`{"name"}`); list photos (`{"day"}`); list days; delete (`{"day","name"}`). |
| GET `/api/m/files/{status,list,get,thumb}`; POST `/api/m/files/{upload,mkdir,rename,delete,mount,writable,unmount,eject}` | Files page, see Files. |
| `/dav/<place>/...` (WebDAV methods) | WebDAV with HTTP Basic, see Files. |
| GET `/api/log` | Action and alert log. `?limit=` 1 to 1000 (default 200), `?kind=`, `?job=`. |

### Events

`/api/events` is a server-sent event stream. Each `data:` line is one JSON object. A `: hb` comment every 25 s keeps idle connections open. A client that falls more than 64 KB behind is dropped, and the page reconnects with a backoff.

| Event | When | JSON |
|---|---|---|
| `jumpbox` | JumpBox module on and a browser connected: status changed (checked every 5 s and after each action) | Parsed jumpboxd `status`: `{"service": "up", "ap": 0\|1, "routing": 0\|1, "busy": 0\|1, "ssid": str, "channel": int, "clients": int, "uplink": "wired"\|"wifi"\|"none", "internet": 0\|1, "tailscale": "off"\|"on"\|"missing", "profiles": [{"name", "vlan": int\|"native", "addr", "on": bool, "up": bool}], "clients_list": [{"mac", "ip": str\|null}], "err": str\|null}`. If jumpboxd fails: `{"service": "down"\|"error", "text": str}`. |
| `health` | Device health on: every sample (10 to 300 s) | `{"battery_pct", "current_ma", "tte_min", "temp_c", "load1", "cpu_mhz", "mem_pct", "zram_mb", "wifi_dbm", "swap_used_mb", "mem_total_mb", "uptime_s": number\|null, "ts": unix s}` |
| `location` | Location on and a browser connected: at most once per interval | `{"gpsd": "connected"\|"down", "fix": "none"\|"2D"\|"3D"\|null, "lat", "lon": number\|null, "age_s": int\|null, "time": str\|null, "sats_used", "sats_seen": int\|null, "osm": url\|null}` |
| `power` | The battery saver switches on or off | `{"saver": bool, "pct": number}` |
| `subghz` | A Sub-GHz tool runs (at most 20 per second) | `{"t": "sweep", "cur", "peak"?, "avg"?, "quiet"?}`, `{"t": "rssi", "v": [dBm]}`, `{"t": "burst", "b"}`, `{"t": "sensor", "d"}`, `{"t": "pkt", "p", "stats"}`, `{"t": "beacon", "stats"}`, `{"t": "state", "tool", "powered", "err"}` |
| `alert` | An alert fires (at most once per rule per 10 min) | `{"rule": str, "text": str}`. `rule` is `battery`, `uplink`, `idle_off` or `<module>.<rule>`. |

## Device acceptance checklist

Manual, on the device, with a phone.

- [ ] Install `jumpbox` 0.2.0, then `jbweb` 0.1.0. `systemctl status jbwebd` runs as user `jbweb`.
- [ ] RSS is 35 MB or less with all modules on (`ps -o rss= -p $(systemctl show -p MainPID --value jbwebd)`).
- [ ] Bind on 10.77.0.1 while the AP is up (`ss -ltn | grep 8780` shows it); it is gone when the hotspot stops.
- [ ] Phone on the hotspot: `http://10.77.0.1:8780`, log in with the password set on the screen ("Web password"), dashboard is live (battery pill, hotspot state, a new alert appears without a reload).
- [ ] Settings > "Web password" on the screen: the phone is logged out and the new password works. Maintenance > "Web password" in the browser: the other phone is logged out, this one stays.
- [ ] JumpBox module: profiles add/delete/toggle, on/off and hotspot-only from the web match the screen app.
- [ ] Reach: ping the gateway via uplink.
- [ ] Health graphs fill. Location shows a gpsd fix or "no fix". gpsd is readable as user `jbweb`.
- [ ] Power: a governor change shows in `/sys/devices/system/cpu/cpufreq/policy0/scaling_governor`; a module switched off, then restart, frees memory; the battery saver kicks in at a temporarily high threshold.
- [ ] NetworkManager does not override `wlan_powersave`: with the hotspot off, `iw dev wlan0 get power_save` matches the setting, also after a reboot.
- [ ] Schedule: an "every 2 min" `report export` runs. An alert reaches the ntfy topic (if you provide one).
- [ ] Job: start, note, end, download the report.
- [ ] Backup, then restore unchanged.
- [ ] Updates: with internet, Check now lists the newer releases (or "up to date"); Install of one asks for the password again, the update log shows `set:`, `installing` and `done`, and the page comes back with the new version. With an add-on installed and no token, its base shows "Needs the add-on token"; after Set token, "Add-on token: set, ends <date>" and the pair installs together.
- [ ] Update helper end to end: turn updates on (password again), upload the same `jbweb_0.1.0_all.deb`. It reinstalls, jbweb comes back, and `/var/log/jbweb-update.log` shows `installing jbweb` then `done`. A .deb of any other package is refused.
- [ ] Port guard: from a LAN PC, ports 8780 and 8443 are unreachable even with a static route to 10.77.0.0/24 via wlan0.
- [ ] HTTPS: `ss -ltn | grep 8443` shows 127.0.0.1 and, with the hotspot up, 10.77.0.1. On an iPhone and an Android phone on the hotspot: the intercom page over http shows "Open secure page"; it opens after the warning; "Trust this JumpBox" installs and the warning is gone; on the https page a call can talk (the microphone prompt appears).
- [ ] Tailscale (if installed): `sudo tailscale serve --bg 8780`, then `https://<device>.ts.net/` loads, the login page says "via Tailscale", and login works with the web password.
- [ ] Schedule: a `jumpbox hotspot-only` run leaves the hotspot on and routing off.
- [ ] Shell: `systemctl --user status jbweb-shell` (as pi) is active. Over https on the hotspot and over Tailscale: the Shell page opens `pi@...`, `top` and `nano` draw properly, `sudo -v` asks for pi's password, the JumpBox screen shows WEB SHELL OPEN. Turn the phone's Wi-Fi off for 10 s and on: the page says reconnecting…, then connected, with the output it missed. A third shell is refused. The log shows `web shell opened from` and `web shell closed after`.
- [ ] Screen: `ls -l /dev/uinput` shows group `jbweb`; `grep -A1 jbweb-remote-keys /proc/bus/input/devices` lists the device. The Screen page shows the JumpBox app live; Take control, the arrows move the menu, Enter acts, holding Esc quits; the JumpBox screen shows REMOTE CONTROL meanwhile. Start LanProbe and LinkProbe from the launcher and drive them the same way. Turn the phone's Wi-Fi off for 10 s and on: the page comes back with the current screen. A third viewer is refused. The log shows `screen viewer from` and `remote control taken by` / `released by`.

## Device facts

- Device `cp0`: Python 3.13.5, sqlite 3.46.1.
- Port 8780 is free (8080 is taken).
- Governor path: `/sys/devices/system/cpu/cpufreq/policy0/scaling_governor` (single policy, root:root 0644).
- gpsd JSON answers on 127.0.0.1:2947 (VERSION release 3.25).
- Binding 10.77.0.1 fails while the AP is down (expected).
