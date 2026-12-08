# JumpBox

A Wi-Fi hotspot for the M5Stack CardputerZero that routes its clients into VLANs on the Ethernet port. Join the
hotspot with a phone or laptop, reach devices on a trunk port's VLANs by IP, and (optionally) get internet and
Tailscale through the uplink.

- **Hotspot**: WPA2 (AES), its own name and a generated password, shown as a QR code on the screen.
- **VLAN profiles**: each one brings up a tagged (or native) interface on the Ethernet port with a static address or
  DHCP; the phone then reaches that network by IP.
- **Uplink**: internet for the phone through Ethernet or the CardputerZero's own Wi-Fi, and Tailscale routes to the
  VLANs if you use Tailscale.
- **Firewall**: an always-on guard for the CardputerZero itself, with zones, timed openings, SSH rate limits and a
  management baseline nothing can remove.
- **Screen app**: tabs for Status, Ports, Wi-Fi, Tailscale, Join, VLANs and Settings, driven with the arrow keys.

Two programs do this: `jumpboxd`, a service that does the networking and never runs as root, and `jumpbox`, the screen
app that controls it over a local socket. The optional web app [jbweb](../jbweb/README.md) adds phone-friendly pages
on top of the same service.

In this README, "cp0" means the CardputerZero.

## What you need

- A **CardputerZero** with the stock launcher (APPLaunch), the user `pi`, and its Debian system with NetworkManager.
  The package pulls in `network-manager`, `nftables`, `polkitd` and `iw`.
- A **phone or laptop** to join the hotspot.
- For VLANs, an Ethernet cable to a switch port (a trunk port for tagged VLANs).
- Optional: **Tailscale**, installed and logged in by you (see Tailscale under Reference).

## Install

On cp0, with the .deb from the GitHub Releases page in `~/debs` (`mkdir -p ~/debs`, then copy it there):

```sh
sudo apt install ~/debs/jumpbox_0.4.0_arm64.deb
sudo reboot
```

- Reboot once after the first install, so user `pi` joins group `jumpbox` (the screen app needs it for the socket).
- The install starts `jumpboxd` and loads the firewall guard. If you are connected to cp0 over its own hotspot, an
  upgrade restarts the hotspot and your session drops; run the install so it finishes anyway:
  `sudo systemd-run --unit=jumpbox-install apt-get install -y --no-remove ~/debs/jumpbox_0.4.0_arm64.deb`
  (`--no-remove`: apt stops rather than remove an installed add-on that needs this exact version).
- JumpBox appears in the CardputerZero's menu (the launcher is restarted by the install).
- What the package changes, and how to remove it, is under Reference.

## First use

1. Open **JumpBox** from the menu and press Enter on **JumpBox** on the Status tab (hotspot and routing; **Hotspot
   only** starts just the hotspot).
2. Open the Join tab (`5`): scan the QR code with the phone, or type the name and password shown. The phone gets a
   `10.77.0.x` address (the default subnet); cp0 is `10.77.0.1`.
3. On the VLANs tab (`6`), add a profile (name, VLAN, address, gateway) and turn it on; the phone can then reach that
   network by IP.
4. Hold Esc to leave the app; the hotspot keeps running. `H` turns the hotspot and routing on or off from any tab.

Nothing on the network changes until you turn JumpBox on. See Safety under Reference for what it does and what it
never does.

## Build from source

JumpBox compiles code from two sibling apps in this repo, so build from a full checkout:

- `apps/linkprobe/src` (`ui/gfx` drawing and its font, `platform` for the screen and keys, `net` for link, ping and
  DHCP gateway) and `apps/linkprobe/cmake` (the version reader and the arm64 toolchain file);
- `apps/lanprobe/src/lan` (the profile parser and `netctl`, which makes every network change and can undo it).

The desktop simulator, on Linux or WSL (`cmake`, a C compiler, `pkg-config` and `libsdl2-dev`), from the repo root:

```sh
cmake -S apps/jumpbox -B build/jb -DJB_BACKEND=sdl
cmake --build build/jb -j
build/jb/jumpbox --demo                          # the screen app against a simulated service
mkdir -p build/shots && build/jb/jumpbox --screenshots build/shots   # every screen as a .ppm
```

The package for cp0 is cross-built on Linux or WSL (`cmake`, `crossbuild-essential-arm64`, `dpkg-deb`):

```sh
bash apps/jumpbox/packaging/build-deb.sh         # -> apps/jumpbox/dist/jumpbox_0.4.0_arm64.deb
```

(`BUILD=<dir>` sets the build directory; the default is `~/build/jb-aarch64`.) Copy it to `~/debs` on cp0 and install
it as above:

```sh
ssh pi@<cp0-address> mkdir -p debs
scp apps/jumpbox/dist/jumpbox_0.4.0_arm64.deb pi@<cp0-address>:debs/
```

The version is set once, in `apps/jumpbox/app-builder.json`: CMake, `jumpbox --version`, the on-screen version and the
.deb name all read it.

## Tests

From the repo root, on Linux or WSL:

```sh
cmake -S apps/jumpbox -B build/jb -DJB_BACKEND=sdl && cmake --build build/jb -j
ctest --test-dir build/jb --output-on-failure
sudo bash apps/jumpbox/tests/test_packaging.sh   # builds the .deb and checks it and its scripts (root, dpkg-deb)
```

ctest also checks this README, `packaging/copyright` and `app-builder.json` (`tests/test_docs.sh`, needs `python3`).
`test_packaging.sh` needs root, `dpkg-deb` and the cross compiler, as for the package above.

## License

Our code is under the **PolyForm Noncommercial License 1.0.0**: you may use, change and share it, for any
noncommercial purpose, free of charge. You may not sell it, and you must keep the credit line (elsattchmo) when you
share it. The full text is in `LICENSE` at the top of the repo and in `packaging/copyright`.

Two third-party parts keep their own licences, both listed in `packaging/copyright`, which the package installs as
`/usr/share/doc/jumpbox/copyright`:

- `third_party/qrcodegen.{c,h}`: the QR Code generator library (C) by Project Nayuki, **MIT**
  (https://www.nayuki.io/page/qr-code-generator-library), vendored unchanged; it draws the Join tab's QR code.
- The screen font, `apps/linkprobe/src/ui/font_data.h`: DejaVu Sans Mono, under the **Bitstream Vera** font licence
  (DejaVu changes are in the public domain).

## Reference

Everything below is detail for when you want to know how something works.

## Versions

One line per version; the newest last.

- 0.2.0: earlier screen; the hotspot's clients in `status` (`clients_list`).
- 0.3.0: screen redesign with real data; the version shown on Settings and by `jumpbox --version`.
- 0.3.4: lighter polling: one nmcli child at a time, refreshes only for what is on screen.
- 0.3.5: the screen shows USB SHARED while jbweb shares a USB device; USB/IP only on loopback, hotspot and Tailscale.
- 0.3.6: the always-on firewall guard, sshd hardening and an SFTP-only listener on port 2222 for backups.
- 0.3.7: a Bluetooth zone, broadcast chatter dropped silently, Tailscale's real WireGuard port; Bluetooth on screen.
- 0.3.8: the Ports tab names the attached Cap.
- 0.3.9: firewall switches, custom rules, the management baseline, changes that would cut you off refused, safe mode.
- 0.3.10: the "Cambium: allow all" switch, a temporary link-local address for radios, the Alignment view.
- 0.3.11: screen PIN lock; low-power mode; battery shown green while plugged in.
- 0.3.13: the CYD as a second Wi-Fi (0.3.12, never installed) dropped.
- 0.3.14: the Wi-Fi "via" chain counts Tailscale as up when a peer answers, for sites that block its login server.
- 0.3.15: the hotspot is plain WPA2, so ESP32 boards see it.
- 0.3.16: the hotspot is WPA2 with AES only.
- 0.4.0: public release: add-ons load from `/usr/lib/jumpbox/plugins`, example addresses in the docs and tests,
  licences listed.

## Add-ons

`jumpboxd` and the screen app load add-ons, shared libraries in `/usr/lib/jumpbox/plugins` (and `plugins/screen` for
the screen app only), at start. An add-on is built for one exact JumpBox version; one built for another version or
another add-on interface is skipped with a line in the log, and JumpBox runs without it. With an add-on loaded, the
version shows as `<version> private`. An add-on can add a firewall switch (it then shows in `fw status` and on jbweb's
Firewall page) or a screen tab. JumpBox itself ships none.
## Safety

- Off by default. Nothing changes on the network until you turn it on (Status > JumpBox, or `H`), unless `start_on_boot=1` or it was on when the device lost power or crashed.
- WPA2-PSK, SSID `JumpBox-<last 4 hex of the wlan0 MAC>`, a generated 12-character password stored in `/etc/jumpbox/jumpbox.conf` (0600, owner `jumpbox`). If no password can be generated or the config is unreadable, the hotspot refuses to start.
- Management (SSH, web UIs, backups): the always-on firewall guard decides, hotspot on or off; see [Security](#security-zones-and-whats-open). The ctl socket is a local Unix socket, not reachable over the network.
- Forwarding: only hotspot -> VLANs and hotspot -> uplink are accepted (plus replies); invalid packets are dropped. New connections arriving from a VLAN, from `eth0` or from `wlan0` are dropped, and nothing is routed between VLANs. Hotspot traffic is masqueraded out each VLAN and the uplink. The base chains keep policy accept so Tailscale's own forwarding keeps working. Turning internet passthrough off does not cut connections that are already open. If IPv4 forwarding was already on before JumpBox (someone else's), JumpBox leaves it as it is and never turns it off.
- ARP: while JumpBox runs, `eth0` and `wlan0` each answer ARP only for their own address (`arp_ignore=1`, set back to 0 when it stops; an interface already set by someone else is left alone). This keeps management over Wi-Fi reachable when the Ethernet port and the Wi-Fi are on the same LAN.
- Never runs as root: `jumpboxd` runs as user `jumpbox` with `CAP_NET_ADMIN CAP_NET_RAW CAP_NET_BIND_SERVICE` only. Every change goes through LanProbe's `netctl` (fork/execvp, absolute paths, journaled undo); the journal is replayed on every daemon start, and SIGTERM undoes everything.

## Security: zones and what's open

The device sits on the Wi-Fi uplink, its own hotspot, Tailscale and (with an address you reach it on) the OT/gear
network over Ethernet. One nft table, `inet cp0_guard` (the **guard**), filters everything arriving for the device
itself. It is loaded at boot before the network (`cp0-guard.service`) and kept by jumpboxd whether or not the
hotspot is on. Anything not listed below is dropped when it is a new connection; replies to the device's own
connections always pass.

| Zone | Interfaces | Open |
|---|---|---|
| Wi-Fi uplink (`wifi`) | `wlan0` | SSH 22 (limited), mDNS, Tailscale WireGuard (UDP 41641), Cambium |
| Ethernet + VLANs (`eth`, OT/gear) | `eth0`, `eth0.*` | SSH 22 (limited), SFTP 2222 (limited), FTP 21 + 50000-50009 only while the FTP window is open, Tailscale WireGuard, Cambium |
| Hotspot (`hotspot`) | `ap0` | SSH 22 (limited), SFTP 2222 (limited), jbweb 8780/8443, USB/IP 3240 while sharing, FTP while open, DHCP, DNS, mDNS, Tailscale WireGuard |
| Tailscale (`tailscale`) | `tailscale0` | SSH 22 (limited), jbweb 8780/8443, SFTP 2222 (limited), USB/IP 3240 while sharing, FTP only if "Allow FTP over Tailscale" is ticked in jbweb |
| Bluetooth (`bluetooth`) | `pan0`, `bnep*` | the hotspot's services for paired, trusted Bluetooth network (PAN) clients: SSH 22 (limited), SFTP 2222 (limited), jbweb 8780/8443, USB/IP 3240 while sharing, FTP while open, DHCP, mDNS |
| Anything else (`other`) | USB NICs, `usb0`, ... | SSH 22 (limited), Tailscale WireGuard, Cambium |

- **Always reachable** (the management baseline, `keep=` in `fw status`; a chain per zone, `keep_<zone>`, evaluated
  before any custom rule): SSH 22 on Wi-Fi, Ethernet, hotspot, Tailscale and Bluetooth, and jbweb 8780/8443 on the
  hotspot, Tailscale and Bluetooth. No custom rule, switch or upgrade can remove it (a custom deny covering it is
  refused). Banned sources (below) are still dropped first.
- **Switches** ("<name>: allow all", `fw <name> all|off`, kept in `/var/lib/jumpbox/fw-policy`): traffic of one
  kind of gear that must never be blocked, admitted as a whole. JumpBox has one, Cambium (below); an add-on can
  register more (see Add-ons), which then show in `fw status` and on jbweb's Firewall page.
- **Cambium** (the "Cambium: allow all" switch, `fw cambium all|off`, on by default, kept in `fw-policy`; jumpbox
  0.3.10): on Wi-Fi, Ethernet and other, UDP *from* 161 (SNMP replies: unicast queries are established anyway,
  this covers a query sent to a broadcast address) and *to* 162 (traps), IPv4 and IPv6, accepted before the silent
  broadcast drop; each source joins `cambium4`/`cambium6` (30 minutes) and is admitted on those zones. jbweb's Links
  page (SNMP polling) and the radio's web UI are outbound: replies pass as established; the 169.254 path is
  plain unicast on eth0. Shortcut: any LAN host sending from UDP 161 or to 162 counts as a radio for 30 minutes.
- **Custom rules** (`fw allow|deny <zone> <tcp|udp> <port|lo-hi> [<addr>]`, `fw unallow <id>`; jbweb's "Allow this"
  and Custom rules): kept in `/var/lib/jumpbox/fw-policy` across reboots, denies before the matrix, allows after it.
- **Your own connection:** a policy change that would no longer admit an established SSH session (from
  `/proc/net/tcp`) or the caller's own (jbweb sends `via <zone> <port> <addr>`) is refused: "This would cut off your
  own connection via Ethernet ... - use another route first".
- **Safe mode** (Cardputer: Settings > Firewall safe mode, Enter twice; ctl `fw safe <minutes>`, root or pi only, so
  never jbweb): SSH and the web on every zone for 30 minutes (timed set `safe`, logged).

- Always: loopback, replies (established/related), ICMP/ICMPv6 essentials (ping limited to 5/s), DHCP and DHCPv6
  client replies. jbweb is never on the Wi-Fi or Ethernet side (Tailscale also reaches it via `tailscale serve`).
- Tailscale's WireGuard port is open on the Wi-Fi, Ethernet, hotspot and other zones, so peers get direct paths
  instead of DERP relays (Tailscale authenticates every packet). It is the port tailscaled really listens on, read
  from its own endpoints (`tailscale status --json`) at each load and on jumpboxd's minute check (the guard reloads
  when it moves); `PORT=` in `/etc/default/tailscaled`, else 41641, only when Tailscale is not running.
- Broadcast and multicast (the router's IGMP queries, SSDP, NetBIOS...) are dropped silently, without the drop log
  or the counters, also when the Wi-Fi AP delivers them as unicast frames.
  Tailscale's peerapi (a random TCP port on the 100.x address) stays closed: `tailscale serve` and MagicDNS are handled
  inside tailscaled and never reach it; only Taildrop and peer DNS-over-HTTPS (exit nodes) would need it.
- Other software's ports are closed too unless listed (for example a Caddy on 443).
- **Limited** = SSH rate limit per source address: 6 new connections a minute after a burst of 6. A source going over
  it is **banned for 15 minutes** on every port (set `banned4`/`banned6`). Already open sessions are not cut.
- **Timed openings** (jbweb asks jumpboxd: `fw open ftp <minutes>`, `fw open usbip`, see the ctl protocol) are nft set
  elements with their own timeout, so a crash can never leave a port open: FTP closes by itself at the end of its
  window, USB/IP within 3 minutes unless jumpboxd keeps refreshing it. A jumpboxd restart puts them back
  (`/run/jumpbox/fw`); a reboot starts closed.
- Drops are counted per zone (`counter drop_<zone>`, unicast only: broadcast/multicast chatter is dropped silently) and
  logged at most 10 a minute per zone (`cp0fw drop <zone> ...` in the kernel log). `fw status` shows the matrix,
  counts, bans, recent sshd login failures per source (22 and 2222) and the last drops.
- The hotspot's own table (`inet jumpbox`, only while the hotspot or routing is on) has forward and NAT chains only:
  input is the guard's alone, so the two can never disagree (in nft, a drop in any table is final).
- sshd (port 22) gets `/etc/ssh/sshd_config.d/40-cp0-harden.conf`: `PermitRootLogin no`, `AllowUsers pi jbbackup`,
  `MaxAuthTries 3`, `LoginGraceTime 20`, `MaxStartups 5:50:20`, `ClientAliveInterval 60`, `X11Forwarding no`.
  Password login for pi stays as it is. The package checks `sshd -t` (and that user pi exists) before reloading ssh; if
  either fails the file is set aside as `.disabled` and ssh is not reloaded.
- SFTP for radio backups also listens on **2222**: a separate sshd, `cp0-sftp.service`
  (`/usr/share/jumpbox/cp0-sftp.conf`): `AllowUsers jbbackup`, `ForceCommand internal-sftp`, chrooted to
  `/srv/backups`, the same host keys. pi can never log in on 2222. It starts once jbweb (0.4.2+) has made
  `/srv/backups/files`.
- **Installs and upgrades** (`/usr/sbin/jumpbox-fw load`) check the new guard with `nft -c` and load it; nothing to
  confirm (0.3.9: no forced 5-minute arm any more). If nft refuses it, the old guard stays.
- **Try changes safely (opt-in only):** `sudo jumpbox-fw arm` (loaded now, reverted in 5 minutes unless
  `sudo jumpbox-fw confirm` or ctl `fw confirm`), and `try` on a policy change (`fw allow ... try`: the previous policy
  comes back in 5 minutes unless `fw confirm`). Only then does `fw status` have `armed=<secs>` above 0 and jbweb show
  its Confirm banner. An unconfirmed `arm` puts the previous table back and holds the guard off
  (`/var/lib/jumpbox/fw-hold`, `reverted=1`) until `sudo jumpbox-fw arm` or `load`.

### If you lose access

1. **Use another route.** The baseline is always open: join the **hotspot** (H on the Cardputer, from any page) or the
   **Bluetooth network** (B makes cp0 discoverable) and use SSH or jbweb there; Tailscale too if it is up.
2. **Safe mode on the device:** Settings > Firewall safe mode, Enter twice: SSH and the web open on every network for
   30 minutes. Then fix the rule (jbweb's Firewall page > Custom rules > Remove, or `fw unallow <id>`).
3. **Banned?** A ban lasts 15 minutes; lift it from another route with jbweb's Unblock or ctl `fw unban <addr>`.
4. **Last resort** (any root shell, e.g. the Cardputer's console): `sudo nft delete table inet cp0_guard` (off until
   jumpboxd's next restart or minute check), or remove `/var/lib/jumpbox/fw-policy` and `sudo systemctl restart
   jumpboxd` (every switch back to its default, no custom rules).

## Screen app

Tabs: 1 Status, 2 Ports, 3 Wi-Fi, 4 Tailscale, 5 Join, 6 VLANs, 7 Settings; the number keys jump straight to a tab (the tab bar shows the numbers; not while a menu, form or editor is open). Navigation is otherwise menu-only: the arrow keys move and Enter acts. Other letters (H for the hotspot, B for Bluetooth, and Y/N only while a pairing code shows aside) do nothing, so a stray key press can't change anything. The header is a strip of 12x12 icons, one per link on the device (Wi-Fi uplink with signal arcs, LAN, hotspot with its client count, Tailscale, Bluetooth: grey off, blue on, green with a phone or laptop connected), grey off, amber connecting, green up, red fault; then, only while in use, the I/O group (mic red while the call line is open, amber muted; speaker; web shell and remote control red); then the battery. The Wi-Fi tab lists the saved networks (NetworkManager profiles for wlan0, not the hotspot's own `jumpbox-ap`) with signal and when last used; a network can have a "via" network: Connect joins via first, waits for Tailscale (Running and online, `via_wait` s), then joins the target and waits for Tailscale there; if Tailscale doesn't come up it goes back to via ("No Tailscale: stayed on <via>"). jumpboxd runs that chain, so it goes on if the screen app quits. + Add network lists what is in range (a rescan at most every 20 s) or takes a typed name; secured ones ask for the password (masked, spaces allowed). The Tailscale tab shows the state, the 100.x address, the tailnet and peers; Enter runs `tailscale up` / `down`; when Tailscale needs a login, the login URL shows as text to open on the phone. The Ports tab has one row per physical port (Ethernet, USB-A, USB-C 1/2, serial console, power, Grove, Cap header, HDMI, audio jack, camera, SD card) with what is on it; Enter shows details, and on Grove in I2C mode Enter scans the bus (read probes only, the internal chips skipped). `--demo` shows the same tabs from a simulation (`src/screen/sim.c`). The CardputerZero's arrow keys reach Linux as the letters F (up), X (down), Z (left) and C (right) — Fn is not reported — so those four letters are the arrows here.

| Key | Action |
|---|---|
| Right / Left (arrow keys = `C` / `Z`; also `/` / `,`, Tab) | next / previous tab |
| Up / Down (arrow keys = `F` / `X`; also `;` / `.`) | select a row (Status, VLANs, Settings) |
| `Enter` | Status: **JumpBox** on/off, or **Hotspot only** (AP on, routing off; again turns the AP off). VLANs: the profile's action menu, or the profile form on **+ Add profile**. Settings: cycle or toggle the row, or edit the text rows (Enter opens the editor, Enter again saves) |
| `Esc` | back to Status; closes the menu, form or editor (nothing saved) |
| `H` | hotspot + routing on, or all off, from any tab; also on the PIN lock screen |
| digits, `Enter` | the PIN lock screen (0.3.11): type the screen PIN, Enter unlocks |
| `B` (or `Enter` on the Bluetooth row) | make cp0 discoverable and pairable over Bluetooth for 2 minutes (through jbweb; only while jbweb reports Bluetooth) |
| `Y` / `N` | only while the blue **BT PAIR** bar shows a pairing code: accept / reject that pairing (compare the code with the phone or laptop first) |
| `Bksp` / `Del` | editor: delete the last character |
| hold `Esc` | exit the app; the daemon keeps running |

Status lists the links (icon, name, one detail line; Enter opens that link's page: Wi-Fi, VLANs, Join, Tailscale), then the action rows (JumpBox on/off, Hotspot only, and **Call**, which rings the web intercom and opens a call screen: Calling... / Connected mm:ss / No answer / Call ended, Enter mutes or unmutes the Cardputer's mic (large **MIC ON** in green or **MIC MUTED** in amber; listening to the phone never stops; calls start with the mic open unless jbweb's "Cardputer mic at call start" setting says muted), Up/Down call volume, Esc hangs up; once the call has ended any key closes the screen; it also opens by itself when the web user calls the site), then the battery time left, or the daemon's last error in red; while the bars below are up the list starts under them. While an intercom call is connected a red **AUDIO LINE OPEN** bar shows under the header on every tab, whoever started the call. While a web shell is open on jbweb (its Shell page, including the minute it waits for a dropped phone to come back) an amber **WEB SHELL OPEN** bar shows there too, under the audio bar if both are up, and **REMOTE CONTROL** (in the same bar) while someone presses this Cardputer's keys from jbweb's Screen page, whose keys arrive through jbweb's virtual keyboard `jbweb-remote-keys` and work like the built-in ones; the app asks jbweb `remote status` every second and the bar can't be turned off. The screen dims (20%) at half the screen timeout and turns off at the timeout; the next key wakes it and is swallowed. Settings rows: screen timeout, hotspot idle off, internet to phones, start on boot, Tailscale routes, Wi-Fi name, Wi-Fi password, hotspot subnet, web address, web password; the list scrolls. Web address is the jbweb URL to open on a phone on the hotspot (read-only). Web password shows the password set from this screen since the app started, else "Enter to set"; it is kept in memory only.

**Editing.** Enter on a text row opens the editor, prefilled with the current value, with the allowed format below it. Every key types: letters (F/X/Z/C too — they are not arrows here), digits, `-` `=`, Shift for `_` `+` `!`..`)`, and `.` `/` `,` `;` (Shift `:` `>` `<` `?`). Bksp deletes the last character (append-only: no cursor). Enter saves: the daemon validates; if it refuses, its reason shows and the editor stays open with your text. Esc cancels. The Web password editor (8-63 characters, no spaces) sends `pw set <text>` to jbweb's socket `/run/jbweb/ctl` instead; saving logs out every open web session.

**VLANs.** The list ends with **+ Add profile**. Enter on a profile opens a menu: Turn on/off, Edit, Delete (Enter twice; the daemon refuses while it is on), Back. Edit needs the profile off. The profile form has Name, VLAN, Address, Gateway, DNS, Save, Cancel; Enter on a field opens the editor. Save writes the line `name vlan addr [gw] [extras] [dns=x]` (`profile add`; an edit is `profile del` then `profile add`, and the old line goes back if the add fails). The line is checked with LanProbe's parser before anything is deleted. Gateway and DNS are prefilled from `/etc/jumpbox/profiles.conf` (readable by group jumpbox); extra addresses are kept as they were.

Demo (no device): `jumpbox --demo` runs an in-process dry-run daemon; `jumpbox --screenshots DIR` writes `01-STATUS .. 07-SETTINGS .ppm` plus the screens reached with keys (`08-EDITOR` .. `25-WIFI-PASSWORD`: menus, forms, the Wi-Fi "via" connect sequence, Tailscale states, the privacy icons, the masked Wi-Fi password).

## Settings (`/etc/jumpbox/jumpbox.conf`, `key=value`)

Change them with `set` over the socket (validated, saved atomically) or by hand with sudo plus `systemctl restart jumpboxd`.

| Key | Values | Default |
|---|---|---|
| `ssid` | 1-32 chars of `[A-Za-z0-9._/:=-]`, not starting with `-` | `JumpBox-XXXX` |
| `psk` | 8-63 chars of `[A-Za-z0-9._/:=-]`, not starting with `-` | generated, 12 chars |
| `subnet` | private IPv4 network /16-/29 (10/8, 172.16/12, 192.168/16), no host bits, e.g. `10.77.0.0/24` | `10.77.0.0/24` |
| `internet_passthrough` | `0`/`1` (`off`/`on`) | `1` |
| `screen_timeout` | `30`, `60`, `120`, `300` s, `0` = never | `60` |
| `idle_off_min` | `0` = never, or `5`-`240` min (the screen cycles 10/30/60/120/never) | `30` |
| `start_on_boot` | `0`/`1` | `0` |
| `tailscale` | `0`/`1` | `0` |
| `uplink` | `auto`, `wired`, `wifi` | `auto` |
| `cpu_governor` | `powersave`, `ondemand`, `conservative`; written to every `cpufreq/policy*/scaling_governor` at start and on `set` (a failed write refuses the `set`) | `ondemand` |
| `via_wait` | `5`-`300` s: how long a Wi-Fi "via" join waits for Tailscale | `45` |
| `wlan_powersave` | `0`/`1` (`off`/`on`): `iw dev wlan0 set power_save`, only while the hotspot is off. A `set` while it is on replies `OK stored (applies when hotspot is off)`; `0` is applied again at every start | `1` |

A `set subnet` that would overlap an active profile is refused, and so is `uplink` other than `wifi` while a native static profile is active.

**Uplink** decides where internet passthrough, NAT and Tailscale go. `auto`: eth0 if it has internet (a TCP connection to a public DNS resolver on port 443, bound to eth0, checked every 60 s), else wlan0 if it is connected, else none. `wired` / `wifi` force one. The hotspot runs on a separate interface `ap0` beside wlan0's station link, **on the station's current channel** (channel 6 when wlan0 is not connected); if the station moves to another channel, the hotspot restarts on it ("AP moved to channel N"), so phones briefly drop. Wi-Fi power save is off while the hotspot runs (`wifi.powersave 2`). SSH over wlan0 survives the hotspot going on and off. Internet passthrough is only offered when the uplink has internet.

**Idle auto-off**: with no hotspot client for `idle_off_min` minutes, hotspot and routing both go off, except when `tailscale=1` and Tailscale is installed: then only the hotspot goes off and routing stays. The reason is shown as the status error.

**Start on boot vs crash restore**: the daemon saves the on/off state and active profiles in `/var/lib/jumpbox/last`. A clean stop (`systemctl stop/restart`, shutdown, SIGTERM) undoes everything and saves "off". If the daemon or device dies while on (crash, power pull), the next start rebuilds the saved state. Otherwise it starts on only if `start_on_boot=1`. Turning it off yourself stays off across reboots.

## Profiles (`/etc/jumpbox/profiles.conf`)

LanProbe's line format, one profile per line, `#` comments:

    # name  vlan|native  a.b.c.d/p|dhcp  gateway  [extra addresses...]  [dns=a.b.c.d]
    mgmt     20      10.20.0.250/24   10.20.0.1
    epmp-ap  30      192.0.2.250/24   192.0.2.1
    epmp-sm  40      192.0.2.251/24   192.0.2.2
    office   native  dhcp

Names are `[A-Za-z0-9_-]`, under 24 chars; at most 32 profiles. JumpBox names the NetworkManager connections `jumpbox-v-<name>` (LanProbe's are `lanprobe-<name>`), so neither app's cleanup touches the other's. The gateway is pinged every 10 s for the "reachable" indicator. Add and remove with `profile add` / `profile del` or edit the file with sudo and restart `jumpboxd`. Rules, enforced when a profile is turned on:

- One active profile per VLAN (`VLAN 30 already in use by epmp-ap`), and only one native.
- One active profile per subnet, whichever VLAN: `<net>/<p> already on VLAN <n>`. A profile overlapping the hotspot subnet is refused (`<subnet> overlaps the hotspot`). DHCP profiles have no known subnet and never clash. Identical subnets on different VLANs (two radios that both answer on 192.0.2.x, say) therefore cannot be on together.
- A native static profile fights the wired uplink for `eth0`, so it is refused unless `uplink=wifi` (`native static profile conflicts with the wired uplink`). Native DHCP and tagged profiles are fine.

Profiles only come up while routing is on; with routing off the active set is remembered.

## ctl protocol

Socket `/run/jumpbox/ctl` (mode 0660, group `jumpbox`, at most 4 clients). One text line in (max 511 bytes, no control characters, trailing CR/LF ignored), one line out: `OK ...` or `ERR <reason>`. Example: `printf 'status\n' | socat - UNIX-CONNECT:/run/jumpbox/ctl`.

| Command | Effect |
|---|---|
| `on` / `off` | hotspot + routing on / everything off |
| `ap on\|off` | hotspot only |
| `routing on\|off` | routing (VLANs, forwarding, uplink) only; the forward/NAT table is loaded whenever the hotspot or routing is on (the input guard always is) |
| `status` | one line, see below |
| `get <key>` / `set <key> <value>` | settings; reply to `get` is `OK <value>` (`get psk` returns the password) |
| `profiles` | `OK name:vlan:addr:on\|off,...` for every profile, `OK -` if none |
| `profile on\|off\|del <name>` | activate / deactivate / remove (`del` refuses an active one: `turn it off first`) |
| `profile add <profiles.conf line>` | append a validated line (`profile exists`, `too many profiles`, or the parse error) |
| `reach ping\|trace <ipv4> [[via] <profile>\|uplink]` | `OK id=<n>`. Ping: 4 ICMP echoes 1 s apart. Trace: ICMP, TTL 1-15, 0.6 s per hop. Runs in a forked child bound (`SO_BINDTODEVICE`) to the profile's device or the chosen uplink (default); a bind failure is `failed`. One at a time (`ERR busy`), killed after 10 s. `ERR no uplink` / `ERR profile not up` when there is no such device |
| `reach get <n>` | `OK state=running\|done\|failed out=<base64 of the first 600 bytes of output>`; only the last reach is kept |
| `export <offset>` | `OK total=<bytes> data=<base64 of up to 600 bytes from offset>` of the backup text: `[settings]`, the `jumpbox.conf` lines (psk included), `[profiles]`, `profiles.conf` verbatim |
| `import begin` / `import chunk <base64>` / `import commit` | restore a backup: chunks of at most 400 base64 characters (300 bytes, so the line fits), 64 KB total. On commit every line is checked with the same parsers as `set` and `profile add` (plus duplicate names and the 32-profile limit); on any error `ERR <line>: <reason>` and nothing changes. Only while JumpBox is off (`turn JumpBox off first`); the remembered active profiles are checked again and dropped if gone or clashing. A bad chunk ends the import |

| `wifi` | `OK <state> <ssid> <signal> <step> <to> <via> <note> [<name> <via> <signal> <age>]...` from the cache (refreshed when older than 3 s): wlan0 `off\|connecting\|up\|failed`, signal 0-100 (`-1` not in range), the via chain's step `idle\|via\|ts\|target\|back`, then each saved network (age: seconds since last used, `-1` never) |
| `wifi scan` | `OK [<ssid> <signal> <secure 0\|1>]...`: in range and not saved; asks NetworkManager to rescan at most every 20 s |
| `wifi connect\|forget <ssid>`, `wifi add <ssid> [<psk>]`, `wifi via <ssid> <via>\|-` | `via` is kept in `/var/lib/jumpbox/wifi-via`; a network with a via gets `connection.autoconnect no` so NetworkManager never skips the chain. `ERR busy connecting: wait` while a chain runs |
| `ts` | `OK <state> <addr> <tailnet> <login_url> <err> [<name> <online> <addr>]...` from `tailscale status --json`; state `Running` (and online), `Reachable` (Running, Self offline, a peer answers pings: login server blocked), `Starting`, `NeedsLogin`, `Stopped`, `NoState`, `failed`, `missing` |
| `ts up\|down` | `tailscale up` / `down` (jumpbox is made the Tailscale operator by the package) |
| `ports` / `port <name>` | `OK [<port> <state 0-3> <summary>]...` / the detail lines of one port (`eth usba usbc1 usbc2 console power grove cap hdmi audio cam sd`) |
| `grove scan` | I2C scan of the Grove bus, only in I2C mode; the result shows in `port grove` |
| `fw open ftp <minutes>` / `fw close ftp` | the FTP window (21 + 50000-50009) on Ethernet/VLANs and the hotspot (and Tailscale when allowed) for 1-240 minutes; opening again starts a new window. `ERR firewall guard not loaded` if the guard is missing |
| `fw open usbip` / `fw close usbip` | USB/IP (3240) on the hotspot and Tailscale while jbweb shares a device |
| `fw allow-ftp-tailscale 0\|1` | jbweb's "Allow FTP over Tailscale"; not kept across a reboot (jbweb sends it again) |
| `fw confirm` | keep an opted-in arm (as `sudo jumpbox-fw confirm`) or a `try` policy change; `ERR nothing to confirm` when neither |
| `fw allow\|deny <zone> <tcp\|udp> <port\|lo-hi> [<addr>]` | a custom rule (`OK <id>`), kept across reboots; a deny can't cover the baseline. Optional `via <zone> <port> <addr>` (the caller's own connection) and `try` at the end |
| `fw unallow <id>` | remove custom rule `<id>` (same `via` / `try`) |
| `fw <switch> all\|off` | a firewall switch: `fw cambium all\|off` is "Cambium: allow all", an add-on may add more (same `via` / `try`) |
| `linklocal on\|off\|status` | cp0's temporary 169.254.1.250/16 on eth0 for jbweb's Links page (a factory Cambium SM is 169.254.1.1): `on` adds or renews it for 30 min with a kernel lifetime (nothing saved, gone by itself), `off` removes it; `OK <on\|off> <secs left>` |
| `fw safe <minutes 1-60>` | safe mode: SSH + web on every zone; only a root or pi peer (the screen app), never jbweb |
| `fw unban <addr>` | lift a ban (one IPv4 or IPv6 address) and its SSH rate count; OK when it was not banned |
| `fw status` | one line of `key=value` for jbweb's firewall page: `guard armed reverted ftp ftp_tailscale usbip zones rules drops bans banned fails events keep custom safe blocked cambium cpeers`, plus the add-ons' switches; the exact format is in `src/common/ctl.h` |

Words in the `wifi`, `ts` and `ports` lines are bare or `"double quoted"` with `\"` and `\\` inside (SSIDs may hold spaces). Every outside command (nmcli, tailscale, amixer, the I2C scan) runs in a child with a time limit; the daemon never waits on one.

`on` and `ap on` fail with `no hotspot password: set psk first` if there is no valid password.

`status` reply: `OK ap=<0|1> routing=<0|1> busy=<0|1> ssid=<s> channel=<n> clients=<n> uplink=<wired|wifi|none> internet=<0|1> tailscale=<off|on|missing> profiles=<list|-> clients_list=<list|-> err=<text|->`

- `ap`/`routing` are the wanted state; `busy=1` while a batch of network changes is being applied.
- `channel` and `clients` are 0 when the hotspot is not up.
- With both `ap=0` and `routing=0` jumpboxd does no network activity at all (no internet probes, gateway pings or `iw` reads; only the one-time Tailscale route clear at start and `wlan_powersave` changes): `uplink=none internet=0` until it is turned on again, when the checks run at once. A failed Tailscale clear while off is retried at the next on. With the hotspot only (`routing=0`) eth0 is never probed, so `uplink` is `wifi` or `none`.
- `profiles` lists the active profiles as `name:vlan:addr:up|down` (`up` = gateway answered the last ping, `vlan` is a number or `native`, `addr` is `a.b.c.d/p` or `dhcp`), comma separated.
- `clients_list` (0.2.0): the hotspot clients as `<mac>@<ip>` comma separated (`ip` from the ARP table on ap0, else NM's dnsmasq leases, else `-`), `-` when none or the hotspot is not up. At most about 8 entries; `clients` has the full count.
- `tailscale`: `off` (setting off), `on`, or `missing` (setting on but `/usr/bin/tailscale` not installed).
- `err` is always last and is free text to the end of the line; `-` means none.

## Tailscale (bring your own)

JumpBox does not install Tailscale. Install and log in yourself (`curl -fsSL https://tailscale.com/install.sh | sh`, `sudo tailscale up`), then once `sudo tailscale set --operator=jumpbox` (tailscaled lets only root or its operator run `tailscale set`, and jumpboxd runs as user `jumpbox`), then turn on Settings > Tailscale routes (`set tailscale 1`). JumpBox then runs `tailscale set --advertise-routes=<networks of the static profiles>` (a failed set is retried once a minute and shown as the status error), clears it when it stops, and sets it again at start so routes a crash left behind go away. Approve the advertised routes in the Tailscale admin console (Machines > the device > Edit route settings) each time the set of networks changes, unless your tailnet auto-approves them. Tailscale traffic enters on `tailscale0`, which the firewall allows to manage the device, and goes out the VLANs masqueraded. With Tailscale routes on, idle auto-off keeps routing and only switches the hotspot off. The Status tab shows `routes on` or `not set up`.

## LanProbe interplay

LanProbe is another CardputerZero app that uses the Ethernet port (it shares its profile parser and `netctl` with
JumpBox). While routing is on or any VLAN may remain, `jumpboxd` holds `/run/jumpbox/eth0.lock` (0644). LanProbe checks it: it shows the `JUMPBOX` banner (the IP tile reads "JumpBox / holds the port"), undoes its own changes once, never silences or reconfigures `eth0`, and refuses test keys with "JumpBox is using the port: turn it off first". Any lock-check error other than "no such file" counts as locked. The lock is removed when JumpBox's undo completes; if a VLAN removal or the undo failed it stays so LanProbe cannot take a port with leftover VLANs.

## What the package changes

The screen app appears in APPLaunch as JumpBox (APPLaunch is restarted by the install). Uninstall:
`sudo apt remove jumpbox` (stops the daemon, which undoes every network change, disables the service and removes the dnsmasq drop-in; `/etc/jumpbox`, `/var/lib/jumpbox` and the `jumpbox` user stay). `sudo apt purge jumpbox` also removes `/etc/jumpbox` (settings, password, profiles) and `/var/lib/jumpbox`; the `jumpbox` user stays.

What the package changes:

- System user/group `jumpbox` (no home, no login); `pi` is added to group `jumpbox`.
- `jumpboxd.service` (enabled on first install only; an upgrade keeps it disabled if you disabled it; sandboxed: `ProtectSystem=strict`, `ProtectHome`, `PrivateTmp`, `NoNewPrivileges`, ...), `/etc/jumpbox/` (0750).
- `/usr/share/polkit-1/rules.d/50-jumpbox.rules`: user `jumpbox` may drive NetworkManager (network-control, settings.modify.system, wifi.share).
- `/etc/dnsmasq.d/jumpbox.conf` (`bind-dynamic`, `except-interface=ap0`) so an existing dnsmasq does not grab the hotspot's DHCP.
- `/usr/lib/tmpfiles.d/jumpbox-cpufreq.conf`: `/sys/devices/system/cpu/cpufreq/policy*/scaling_governor` group `jumpbox`, mode 0664, so jumpboxd can set the CPU governor without a new capability. The unit applies it as root before each start (`ExecStartPre=-+systemd-tmpfiles --create jumpbox-cpufreq.conf`).
- `/etc/sysctl.d/90-jumpbox-zram.conf`: `vm.swappiness=180`, `vm.page-cluster=0`. No zram-generator config: the OS's zram/swap is left as is.
- The firewall guard (`cp0-guard.service`, `/usr/sbin/jumpbox-fw`), the sshd drop-in
  `/etc/ssh/sshd_config.d/40-cp0-harden.conf` and the SFTP-only listener `cp0-sftp.service` on port 2222: see Security.
- User `jumpbox` joins group `i2c` (the Grove scan) and becomes Tailscale's operator when Tailscale is installed and has
  none.
- Depends: network-manager, nftables, polkitd, iw.

## Known limitation: one Wi-Fi radio

While the hotspot runs, the CardputerZero's CYW43439 Wi-Fi chip shares one radio between `ap0` and the `wlan0` uplink. Traffic the Cardputer starts over `wlan0` works (hotspot clients' internet via a Wi-Fi uplink, Tailscale), but connections *from* the LAN to `wlan0`'s address stop being delivered after about a minute and stay broken until the hotspot stops. Measured: router pings from the device kept working while a LAN PC could not reach it. While JumpBox is on, reach the Cardputer through the hotspot (`ssh pi@10.77.0.1` from a phone or laptop on JumpBox Wi-Fi) or Tailscale.
