# JumpBox

A Wi-Fi hotspot for the M5Stack CardputerZero that routes its clients into VLANs on the Ethernet port. Join the
hotspot with a phone or laptop, reach devices on a trunk port's VLANs by IP, and (optionally) get internet and
Tailscale through the uplink.

- **Hotspot**: WPA2 (AES), its own name and a generated password, shown as a QR code on the screen.
- **VLAN profiles**: each one brings up a tagged (or native) interface on the Ethernet port with a static address or
  DHCP; the phone then reaches that network by IP.
- **Uplink**: internet for the phone through Ethernet, the CardputerZero's own Wi-Fi, your phone's hotspot or your
  phone's Bluetooth tethering, in the order you choose, with auto-find and auto-join of preferred Wi-Fi networks and
  phones; Tailscale routes to the VLANs if you use Tailscale.
- **Radios**: switch the Wi-Fi and Bluetooth radios off and on; the choice survives a reboot.
- **Tailscale and setup from the screen**: the Tailscale tab logs in with a QR code; the Set up page links a phone in a
  few minutes with no typing on the Cardputer (two QR codes, then jbweb's Connect wizard on the phone).
- **Firewall**: an always-on guard for the CardputerZero itself, with zones, timed openings, SSH rate limits and a
  management baseline nothing can remove.
- **Screen app**: tabs for Connections (the start page: In and Out lines, six tiles, and a CYD strip when a CYD is linked), Status, Ports, Wi-Fi, Tailscale, Join, VLANs, Settings and, with CYD+ installed, CYD; you pick which show and in what order. Driven with the arrow keys, or by touch on the CYD (tap a tab, tile, row or dialog button).

Two programs do this: `jumpboxd`, a service that does the networking and never runs as root, and `jumpbox`, the screen
app that controls it over a local socket. The optional web app [jbweb](../jbweb/README.md) adds phone-friendly pages
on top of the same service.

What you can do over each connection (hotspot, phone, Tailscale, USB, the CYD), with screenshots:
[docs/GUIDE.md](./docs/GUIDE.md).

![Connections, the start page of the screen app](./docs/shots/connections.png)

In this README, "cp0" means the CardputerZero.

## What's new since 0.4.0

0.4.0 was the last public release; this is 0.10.0. In short (each line is under Versions):

- **0.5: Tailscale from the screen.** The Tailscale tab logs in with a QR code and switches Tailscale, the exit node,
  Offer exit node, Accept routes, Accept DNS, Serve jbweb and Log out.
- **0.6: the Connect wizard and phone uplinks.** A Set up page (opened on first boot) links a phone with two QR codes;
  the uplink order covers Ethernet, Wi-Fi, the phone's hotspot and the phone's Bluetooth internet, with auto-find that
  waits until the link is idle; cp0 rejoins the phone's Bluetooth tethering whenever it is missing.
- **0.7: Connections and touch.** A Connections tab first (path, six tiles), and taps work on the CYD.
- **0.8: your tabs and the CYD tab.** Settings > Tabs picks the tabs and their order; a CYD tab shows CYD Screen's
  pages, including its settings; Settings rows for Via wait, Wi-Fi power save and CPU.
- **0.9: radios and auto-join.** Wi-Fi and Bluetooth radio switches, a preferred order for saved Wi-Fi networks and
  phones with per-entry Auto-join, and auto-join that moves to a higher network in range.

## What you need

- A **CardputerZero** with the stock launcher (APPLaunch), the user `pi`, and its Debian system with NetworkManager.
  The package pulls in `network-manager`, `nftables`, `polkitd` and `iw`.
- A **phone or laptop** to join the hotspot.
- For VLANs, an Ethernet cable to a switch port (a trunk port for tagged VLANs).
- Optional: **Tailscale**, installed and logged in by you (see Tailscale under Reference).

## Install

On cp0, with the .deb from the GitHub Releases page in `~/debs` (`mkdir -p ~/debs`, then copy it there):

```sh
sudo apt install ~/debs/jumpbox_0.10.0_arm64.deb
sudo reboot
```

- Reboot once after the first install, so user `pi` joins group `jumpbox` (the screen app needs it for the socket).
- The install starts `jumpboxd` and loads the firewall guard. If you are connected to cp0 over its own hotspot, an
  upgrade restarts the hotspot and your session drops; run the install so it finishes anyway:
  `sudo systemd-run --unit=jumpbox-install apt-get install -y --no-remove ~/debs/jumpbox_0.10.0_arm64.deb`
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
bash apps/jumpbox/packaging/build-deb.sh         # -> apps/jumpbox/dist/jumpbox_0.10.0_arm64.deb
```

(`BUILD=<dir>` sets the build directory; the default is `~/build/jb-aarch64`.) Copy it to `~/debs` on cp0 and install
it as above:

```sh
ssh pi@<cp0-address> mkdir -p debs
scp apps/jumpbox/dist/jumpbox_0.10.0_arm64.deb pi@<cp0-address>:debs/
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
- 0.5.0: Tailscale from the screen: the Tailscale tab logs in with a QR code and switches Tailscale, the exit node,
  Offer exit node, Accept routes, Accept DNS, Serve jbweb and Log out; the `ts` ctl verbs behind it, and `ts info`.
- 0.6.0: the Connect wizard: a Set up page on the screen (two QR codes and the progress), opened on first boot, and the
  new connection-policy settings and ctl verbs behind jbweb's wizard. The uplink order covers Ethernet, Wi-Fi, the
  phone's hotspot and the phone's Bluetooth internet, with auto-find that waits for the link to be idle; the `phone`
  firewall zone (the phone's hotspot, the phone's Bluetooth tethering); `bluetooth` is now `pan0` only.
- 0.6.1: with auto-find on, cp0 rejoins the phone's Bluetooth tethering whenever it's missing (it is a way in, whatever the
  uplink): a try at each look, the wait doubling from 1 to 10 minutes while the phone doesn't offer it.
- 0.6.2: the phone's Bluetooth tethering is rejoined with JumpBox off too (it is a way in to cp0, not only an uplink).
- 0.6.3: status says cp0's address on the phone's Bluetooth tether (`phone_bt=`); the Status tab's Bluetooth row shows "phone: open <address>:8780".
- 0.6.4: Ports tab: the Cap shows what the last Detect found (grey, "last Detect: ..."), never as fitted: Caps come and go.
- 0.7.0: Connections tab first (path banner and six tiles: Wi-Fi, Ethernet, Tailscale, Phone, USB, Hotspot), and touch: taps work in the screen app on the CYD (tabs, tiles, rows, dialog buttons).
- 0.7.1: Connections: with the hotspot on but not routing, internet reads as not measured (Tailscale stays a way in); the Ethernet tile says "Off" in USB device mode and shows an adapter fault; ports are read every 10 s, only with the screen on; touch: a taller pairing bar with wider Yes/No.
- 0.7.2: on the CYD (touch) the Bluetooth pairing bar's full height is left free, so the first Status / Set up row is no longer under it.
- 0.8.0: configurable tabs (Settings > Tabs on the screen, Screen tabs on jbweb's JumpBox page; none saved means every tab), a CYD tab that shows cydscreen's Status, Picture, Screens and Video pages, Connections with In/Out lines and a CYD strip, and Settings rows for Via wait, Wi-Fi power save and CPU.
- 0.8.1: a tabs change that hides the CYD tab drops a half-typed CYD link, as leaving it does; the Wi-Fi add list has a Back button on touch screens; the password hint no longer names a tab number.
- 0.8.2: the Connections USB tile says Dev mode (cz.ps1 web) and the In line no longer lists a USB computer: the controller never reports an unplugged cable.
- 0.8.3: the CYD tab has a Settings page (after Video) with every CYD setting the other pages don't have, by group: Enter or Bksp steps through the choices.
- 0.8.4: the CYD Settings page keeps its rows when one read of the settings is slow, says where a setting with no choices (the SSID) is set, and its screenshot shows cydscreen 0.22.2.
- 0.8.5: turning JumpBox off after switching to USB device mode no longer shows "undo: sysctl ... eth0 ... No such file": Ethernet is gone in device mode, and its ARP setting with it.
- 0.9.0: radio switches (Wi-Fi, Bluetooth), a preferred order for saved Wi-Fi networks and phones with per-entry Auto-join, auto-join that switches to a higher one in range, and radio rows on the screen app.
- 0.9.1: a JumpBox first turned on before 0.8.5 no longer shows "undo: sysctl -w ... eth0 ... No such file" when turned off in USB device mode: its saved undo steps get the same fix.
- 0.9.2: the hotspot no longer restarts every 10 s when the Wi-Fi uplink roams between access points on different channels: it follows the uplink's channel only after 30 s on it, and at most once every 5 minutes.
- 0.10.0: passwords show as you type them; the built-in keyboard's symbols (Sym layer) work in every text field, and the hotspot password may hold any of them (no space); the web pages open at `http://cp0.local`, no port, on the hotspot with or without Tailscale on the phone, and Settings > Web address changes the name (`web_name`); the Join tab swaps between the hotspot's QR code and the web page's (Enter or a tap).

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
| Wi-Fi uplink (`wifi`) | `wlan0`, except while it is on the phone's hotspot | SSH 22 (limited), mDNS, Tailscale WireGuard (UDP 41641), Cambium |
| Ethernet + VLANs (`eth`, OT/gear) | `eth0`, `eth0.*` | SSH 22 (limited), SFTP 2222 (limited), FTP 21 + 50000-50009 only while the FTP window is open, Tailscale WireGuard, Cambium |
| Hotspot (`hotspot`) | `ap0` | SSH 22 (limited), SFTP 2222 (limited), jbweb 8780/8443, USB/IP 3240 while sharing, FTP while open, DHCP, DNS, mDNS, Tailscale WireGuard |
| Tailscale (`tailscale`) | `tailscale0` | SSH 22 (limited), jbweb 8780/8443, SFTP 2222 (limited), USB/IP 3240 while sharing, FTP only if "Allow FTP over Tailscale" is ticked in jbweb |
| Bluetooth (`bluetooth`) | `pan0` only (its `bnep*` ports reach the device as the bridge; a `bnep*` seen on its own is the `phone` zone) | the hotspot's services for paired, trusted Bluetooth network (PAN) clients: SSH 22 (limited), SFTP 2222 (limited), jbweb 8780/8443, USB/IP 3240 while sharing, FTP while open, DHCP, mDNS |
| Phone (`phone`) | `bnep*` (cp0's own Bluetooth tether: the device as PAN user of the phone's Bluetooth tethering, `phone_bt`), and `wlan0` only while it is joined to the phone's hotspot (the profile whose uuid is `phone_hotspot`; fail-closed: if that cannot be told, `wlan0` stays `wifi`) | SSH 22 (limited), jbweb 8780/8443, mDNS |
| Anything else (`other`) | USB NICs, `usb0`, ... | SSH 22 (limited), Tailscale WireGuard, Cambium |

With an open phone hotspot (no password), any network with the same name gets the `phone` zone (jbweb reachable from it): give the phone's hotspot a password.

- **Always reachable** (the management baseline, `keep=` in `fw status`; a chain per zone, `keep_<zone>`, evaluated
  before any custom rule): SSH 22 on Wi-Fi, Ethernet, hotspot, Tailscale, Bluetooth and phone, and jbweb 8780/8443 on the
  hotspot, Tailscale, Bluetooth and phone. No custom rule, switch or upgrade can remove it (a custom deny covering it is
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

Tabs: 1 Connections (the start page and where Esc returns: an In line with the live ways in and an Out line with the uplink and whether the internet answers, then six tiles, Wi-Fi, Ethernet, Tailscale, Phone, USB and Hotspot, and with a CYD linked a one-line strip of its link, fps, what it shows and battery (read from cydscreen every 5 s while the page shows, without waking the CYD); the arrows move over the tiles and down to the strip, and Enter opens one, the strip the CYD tab), 2 Status, 3 Ports, 4 Wi-Fi, 5 Tailscale, 6 Join, 7 VLANs, 8 Settings, then an add-on's tab on 9; the number keys jump straight to a tab (the tab bar shows the numbers; not while a menu, form or editor is open). Navigation is otherwise menu-only: the arrow keys move and Enter acts. Other letters (H for the hotspot, B for Bluetooth, and Y/N only while a pairing code shows aside) do nothing, so a stray key press can't change anything. The header is a strip of 12x12 icons, one per link on the device (Wi-Fi uplink with signal arcs, LAN, hotspot with its client count, Tailscale, Bluetooth: grey off, blue on, green with a phone or laptop connected), grey off, amber connecting, green up, red fault; then, only while in use, the I/O group (mic red while the call line is open, amber muted; speaker; web shell and remote control red); then the battery. The Wi-Fi tab lists the saved networks (NetworkManager profiles for wlan0, not the hotspot's own `jumpbox-ap`) with signal and when last used; a network can have a "via" network: Connect joins via first, waits for Tailscale (Running and online, `via_wait` s), then joins the target and waits for Tailscale there; if Tailscale doesn't come up it goes back to via ("No Tailscale: stayed on <via>"). jumpboxd runs that chain, so it goes on if the screen app quits. + Add network lists what is in range (a rescan at most every 20 s) or takes a typed name; secured ones ask for the password (masked, spaces allowed). The Tailscale tab shows the state and the 100.x address, then a row per switch: Log in (when Tailscale needs a login: Enter shows the login link as a QR code to scan with the phone, with the link beside it), Tailscale on/off, Exit node (a picker of the peers that offer one, a green dot online, grey and refused offline, and Off; a peer asks first, and the LAN and hotspot stay reachable through it), Offer exit node, Accept routes, Accept DNS, Hostname (shown only), Serve jbweb (over Tailscale HTTPS) and Log out. Turning Tailscale off and logging out ask first (Cancel sends nothing). A change can take tailscale up to 10 s: its row shows `...` meanwhile and the screen keeps working; a refusal shows as a message, a later failure (Serve, login) in red on the Log out row or under the rows. A switch whose state is not known yet can't be changed. Log out and Tailscale off also cancel a login, or a Serve, that is still waiting. The Ports tab has one row per physical port (Ethernet, USB-A, USB-C 1/2, serial console, power, Grove, Cap header, HDMI, audio jack, camera, SD card) with what is on it; Enter shows details, and on Grove in I2C mode Enter scans the bus (read probes only, the internal chips skipped). `--demo` shows the same tabs from a simulation (`src/screen/sim.c`). The CardputerZero's arrow keys reach Linux as the letters F (up), X (down), Z (left) and C (right) — Fn is not reported — so those four letters are the arrows here.

| Key | Action |
|---|---|
| Right / Left (arrow keys = `C` / `Z`; also `/` / `,`, Tab) | next / previous tab |
| Up / Down (arrow keys = `F` / `X`; also `;` / `.`) | select a row (Status, VLANs, Settings) |
| `Enter` | Status: **JumpBox** on/off, or **Hotspot only** (AP on, routing off; again turns the AP off). VLANs: the profile's action menu, or the profile form on **+ Add profile**. Settings: cycle or toggle the row, or edit the text rows (Enter opens the editor, Enter again saves) |
| `Esc` | back to Connections (the start page); closes the menu, form or editor (nothing saved) |
| `H` | hotspot + routing on, or all off, from any tab; also on the PIN lock screen |
| digits, `Enter` | the PIN lock screen (0.3.11): type the screen PIN, Enter unlocks |
| `B` (or `Enter` on the Bluetooth row) | make cp0 discoverable and pairable over Bluetooth for 2 minutes (through jbweb; only while jbweb reports Bluetooth) |
| `Y` / `N` | only while the blue **BT PAIR** bar shows a pairing code: accept / reject that pairing (compare the code with the phone or laptop first) |
| `Bksp` / `Del` | editor: delete the last character |
| hold `Esc` | exit the app; the daemon keeps running |

Status lists the links (icon, name, one detail line; Enter opens that link's page: Wi-Fi, VLANs, Join, Tailscale), then the action rows (JumpBox on/off, Hotspot only, and **Call**, which rings the web intercom and opens a call screen: Calling... / Connected mm:ss / No answer / Call ended, Enter mutes or unmutes the Cardputer's mic (large **MIC ON** in green or **MIC MUTED** in amber; listening to the phone never stops; calls start with the mic open unless jbweb's "Cardputer mic at call start" setting says muted), Up/Down call volume, Esc hangs up; once the call has ended any key closes the screen; it also opens by itself when the web user calls the site), then the battery time left, or the daemon's last error in red; while the bars below are up the list starts under them. While an intercom call is connected a red **AUDIO LINE OPEN** bar shows under the header on every tab, whoever started the call. While a web shell is open on jbweb (its Shell page, including the minute it waits for a dropped phone to come back) an amber **WEB SHELL OPEN** bar shows there too, under the audio bar if both are up, and **REMOTE CONTROL** (in the same bar) while someone presses this Cardputer's keys from jbweb's Screen page, whose keys arrive through jbweb's virtual keyboard `jbweb-remote-keys` and work like the built-in ones; the app asks jbweb `remote status` every second and the bar can't be turned off. The screen dims (20%) at half the screen timeout and turns off at the timeout; the next key wakes it and is swallowed. Settings rows: screen timeout, hotspot idle off, internet to phones, start on boot, Tailscale routes, Auto-find (on/off), Uplink order (Enter cycles three presets: Ethernet first, Wi-Fi first, phone first), Wi-Fi name, Wi-Fi password, hotspot subnet, web address, web password, Set up (opens the Set up page), firewall safe mode, screen PIN, low power; the list scrolls. Web address is the jbweb URL to open on a phone on the hotspot (read-only). Web password shows the password set from this screen since the app started, else "Enter to set"; it is kept in memory only.

**Editing.** Enter on a text row opens the editor, prefilled with the current value, with the allowed format below it. Every key types: letters (F/X/Z/C too — they are not arrows here), digits, `-` `=`, Shift for `_` `+` `!`..`)`, and `.` `/` `,` `;` (Shift `:` `>` `<` `?`). Bksp deletes the last character (append-only: no cursor). Enter saves: the daemon validates; if it refuses, its reason shows and the editor stays open with your text. Esc cancels. The Web password editor (8-63 characters, no spaces) sends `pw set <text>` to jbweb's socket `/run/jbweb/ctl` instead; saving logs out every open web session.

**VLANs.** The list ends with **+ Add profile**. Enter on a profile opens a menu: Turn on/off, Edit, Delete (Enter twice; the daemon refuses while it is on), Back. Edit needs the profile off. The profile form has Name, VLAN, Address, Gateway, DNS, Save, Cancel; Enter on a field opens the editor. Save writes the line `name vlan addr [gw] [extras] [dns=x]` (`profile add`; an edit is `profile del` then `profile add`, and the old line goes back if the add fails). The line is checked with LanProbe's parser before anything is deleted. Gateway and DNS are prefilled from `/etc/jumpbox/profiles.conf` (readable by group jumpbox); extra addresses are kept as they were.

Demo (no device): `jumpbox --demo` runs an in-process dry-run daemon; `jumpbox --screenshots DIR` writes `01-CONNECT .. 08-SETTINGS .ppm` plus the screens reached with keys (`08-EDITOR` .. `34-TAILSCALE-ERROR`: menus, forms, the Wi-Fi "via" connect sequence, Tailscale states, the privacy icons, the masked Wi-Fi password, the Tailscale exit node picker, off confirm, login QR and an error).

### Tabs, the CYD tab and the CYD strip (0.8.0)

- **Tabs.** Settings > Tabs picks which tabs show and in what order (up to 10; Connections and Settings are always there, and the number keys follow the order). jbweb's JumpBox page has the same list (Screen tabs). It is stored as `tabs=` (`get tabs` / `set tabs a,b,c`); never set, it reads `-` and every available tab shows.
- **CYD tab.** Where cydscreen is installed (`/run/cydscreen` exists: its tmpfiles.d makes it at boot) a CYD tab shows its Status, Picture, Screens and Video pages, drawn by the same code as the CYD+ app: Left/Right change page, Up/Down pick a row, Enter acts, Esc leaves. Without cydscreen the tab is not offered.
- **Connections.** The page has an **In** line (the ways in) and an **Out** line (the uplink, then whether the internet answers). With a CYD linked a one-line strip at the bottom shows its link, frame rate and what it shows (read every 5 s while the page is up, without waking the CYD); Enter or a tap on it opens the CYD tab.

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
| `uplink` | legacy, migrated into `uplink_order` (see below): `auto`, `wired`, `wifi` | `auto` |
| `cpu_governor` | `powersave`, `ondemand`, `conservative`; written to every `cpufreq/policy*/scaling_governor` at start and on `set` (a failed write refuses the `set`) | `ondemand` |
| `via_wait` | `5`-`300` s: how long a Wi-Fi "via" join waits for Tailscale | `45` |
| `wlan_powersave` | `0`/`1` (`off`/`on`): `iw dev wlan0 set power_save`, only while the hotspot is off. A `set` while it is on replies `OK stored (applies when hotspot is off)`; `0` is applied again at every start | `1` |
| `uplink_order` | a comma list of `ethernet`, `wifi`, `phone-hotspot`, `phone-bt`, best first; unknown names and repeats are dropped, a kind left out is never used; `-` or empty resets it | `ethernet,wifi,phone-hotspot,phone-bt` |
| `autofind` | `0`/`1`: look in the background for a better uplink | `1` |
| `autofind_every` | `30`-`600` s between looks | `60` |
| `autofind_preempt` | `0`/`1`: switch even while the current link is in use | `0` |
| `phone_bt` | the phone's Bluetooth MAC (`aa:bb:cc:dd:ee:ff`, stored lowercase), or empty; set by `phone bt`, cleared by `phone forget bt` | empty |
| `phone_hotspot` | the NetworkManager uuid of the phone's hotspot profile, or empty; set by `phone hotspot`, cleared by `phone forget hotspot` | empty |
| `wifi_radio` | `0`/`1` (`off`/`on`): the Wi-Fi radio; set by `radio wifi on\|off`, kept across reboots | `1` |
| `bt_radio` | `0`/`1`: the Bluetooth radio (rfkill soft block); set by `radio bt on\|off`, kept across reboots | `1` |
| `wifi_order` | up to 16 NetworkManager connection uuids, comma separated, best first; set by `wifi order <ssid>...`, `-` clears | empty |
| `wifi_autojoin` | `0`/`1`: switch to a higher network in `wifi_order` when it is in range | `1` |
| `bt_pref` | up to 8 `aa:bb:cc:dd:ee:ff:0\|1` entries (phone MAC, its Auto-join), comma separated, best first; set by `bt pref`, `-` clears. An existing `phone_bt` becomes `<mac>:1` on upgrade | empty |
| `bt_autojoin` | `0`/`1`: try the preferred phones in order when no uplink is up. On upgrade it takes `autofind`'s value (only when the whole file is loaded) | `1` |
| `setup_done` | `0`/`1`: the Connect wizard has finished (an existing install without the key counts as done) | `0` on a new install |

A `set subnet` that would overlap an active profile is refused, and so is `uplink` other than `wifi` while a native static profile is active. `uplink` is the older single choice: `set uplink wired|wifi` still works and rewrites `uplink_order` to that one kind, and a config with `uplink` but no `uplink_order` is read that way. The Connect wizard and the screen use `uplink_order`.

**Uplink** decides where internet passthrough, NAT and Tailscale go. The policy is `uplink_order` (see "Uplink order and auto-find" below): the first kind in the order that is usable now. Ethernet counts when eth0 has internet (a TCP connection to a public DNS resolver on port 443, bound to eth0, checked every 60 s), or when it is the only kind in the order. The legacy `uplink` key (`auto`, `wired`, `wifi`) is no policy of its own: an older config holding it, or a `set uplink`, is migrated into `uplink_order` (above). The hotspot runs on a separate interface `ap0` beside wlan0's station link, **on the station's current channel** (channel 6 when wlan0 is not connected); if the station moves to another channel, the hotspot restarts on it ("AP moved to channel N"), so phones briefly drop. Wi-Fi power save is off while the hotspot runs (`wifi.powersave 2`). SSH over wlan0 survives the hotspot going on and off. Internet passthrough is only offered when the uplink has internet.

**Idle auto-off**: with no hotspot client for `idle_off_min` minutes, hotspot and routing both go off, except when `tailscale=1` and Tailscale is installed: then only the hotspot goes off and routing stays. The reason is shown as the status error.

**Start on boot vs crash restore**: the daemon saves the on/off state and active profiles in `/var/lib/jumpbox/last`. A clean stop (`systemctl stop/restart`, shutdown, SIGTERM) undoes everything and saves "off". If the daemon or device dies while on (crash, power pull), the next start rebuilds the saved state. Otherwise it starts on only if `start_on_boot=1`. Turning it off yourself stays off across reboots.

### Uplink order and auto-find (0.6.0)

`uplink_order` lists the kinds of link cp0 can take its internet from, best first: `ethernet`, `wifi` (a saved Wi-Fi network), `phone-hotspot` (the phone's hotspot, joined with wlan0) and `phone-bt` (the phone's Bluetooth tethering: the `bnep*` device that is in no bridge, since jbweb-btd's NAP ports are `bnep*` too, bridged into `pan0`). jumpboxd takes the first kind in the order that is usable now.

- **NetworkManager priorities:** the only `connection.autoconnect-priority` jumpboxd writes is the phone hotspot's: one above every other saved Wi-Fi network when `phone-hotspot` comes before `wifi` in the order, one below when it comes after (range -999 to 999). Your own networks' priorities and autoconnect are never changed, so their order among themselves stays NetworkManager's.
- **Route metrics:** `ipv4.route-metric` and `ipv6.route-metric` are written relative to Ethernet (eth0's own connection keeps NetworkManager's default of 100): a kind n places after Ethernet gets 100 + 10 x n, a kind before it gets less, and a kind left out of the order gets a large metric. With Ethernet left out of the order, the kinds get 200, 300, 400 by position, so none ties eth0's 100. They go on every saved Wi-Fi profile, the phone's hotspot profile and `jumpbox-phone-bt`, and live on wlan0 for the network it is on, so the default route follows the order.
- **Auto-find** (`autofind`, every `autofind_every` s): looks for a better kind in the order and joins it.
- **The idle rule:** it never switches while the current link is in use: an SSH session, a USB/IP share, a hotspot client, an open web shell, screen mirror, file transfer or page (jbweb tells jumpboxd with `busy`). It switches at the next look after all of those stop. With `autofind_preempt=1` it switches anyway. With no uplink at all the same rule holds: it joins at the first look while nothing is in use, and waits while something is (a Wi-Fi join moves the hotspot's channel). `uplink` shows what it would do and why.
- **NAT:** hotspot clients are masqueraded out every usable uplink, so a change of uplink keeps them online. eth0 counts only when it has internet (never a LAN or mesh port without it). Nothing new is forwarded in from any uplink (eth0, wlan0 and every `bnep*`), so cp0 is never an open router for the network it takes its internet from. The default route and the NAT follow the same order.

### Radios and auto-join (0.9.0)

- **Radios:** `radio wifi|bt on|off` switches the Wi-Fi radio (`nmcli radio wifi`) or the Bluetooth radio (the rfkill soft block). The choice is saved in `wifi_radio` / `bt_radio` and applied again at every start, so off survives reboots. With Wi-Fi off the hotspot cannot start ("Wi-Fi is off"); with Bluetooth off nothing can be made discoverable ("Bluetooth is off"). This is not the "turn it on in Services" message, which means bluetooth.service itself is stopped. `status` carries `wifi_radio=` and `bt_radio=`. A config import keeps the live radio state.
- **Preferred Wi-Fi order:** `wifi order <ssid>...` saves the order (as uuids) and writes `connection.autoconnect-priority` on those networks, spaced 10 x (n - i) for the i-th of n (0-based), so the phone hotspot's one-above/one-below rule always fits between them. `wifi order -` stops preference switching but leaves the priorities it wrote in NetworkManager; so does dropping a network from the order (it keeps its old priority until you change it). `wifi auto <ssid> 0|1` is a network's Auto-join.
- **Auto-join (Wi-Fi):** every `autofind_every` s it looks at the networks NetworkManager already scanned (no rescan) and, if one higher in the order than the network wlan0 is on is in range, autoconnect, without a via, joins it; if that join fails it goes back to the previous network and the failed one is not tried again for 600 s. It never joins the phone's hotspot.
- **Auto-join (Bluetooth):** with `bt_autojoin` on and no uplink, it tries the phones in `bt_pref` in order (the profile `jumpbox-phone-bt` is pointed at each; `phone_bt` stays the one it points at), then the usual back-off. It never takes over a tether that is up.
- **The idle rule** is the one of auto-find: nothing switches while the current link is in use, unless `autofind_preempt=1`.
- **`autojoin`** (read-only) answers `OK <wifi_state> <wifi_name> <bt_state> <bt_name> <hotspot_ssid>` (Wi-Fi states: `off`, `no-order`, `radio-off`, `idle`, `joining`, `waiting`; Bluetooth the same without `no-order`).

### The Connect wizard (0.6.0)

The wizard links a phone to cp0 and sets up its connections in a few minutes, with no typing on the Cardputer.

- **How it starts:** by itself on first boot (the Set up page opens when `setup_done=0`, the saved Wi-Fi list has been read and is empty); from the screen, Settings > Set up; or from jbweb, More > Set up. An install that already has a `jumpbox.conf` without the key is treated as set up.
- **The Set up page** shows two QR codes in turn and then the progress. QR 1 joins the JumpBox hotspot. QR 2 opens `http://<hotspot gateway>:8780/setup?t=<token>` on the phone: a one-time sign-in (10 minutes, one use, a new code is fetched when the page shows again, at 9 minutes and when the screen wakes). jbweb's Connect wizard then takes over on the phone, and the screen ticks off each finished step (Phone linked, Web password, Bluetooth, Wi-Fi uplink, Tailscale, Uplink order, Auto-find). Enter moves on, Esc leaves, `H` still switches the hotspot.
- **The cards** in the wizard (see jbweb's README): the password, Bluetooth (pair by comparing a 6-digit code), Wi-Fi and the phone's hotspot, Tailscale, the uplink order, auto-find, and a summary with one live test per link.
- **iPhone:** an iPhone can't join cp0's Bluetooth network, so the wizard says so and skips that step; use the iPhone's Personal Hotspot over Wi-Fi.

### Bluetooth diagnostics (0.6.0)

When a phone won't pair, `bt diag` (and jbweb's `/api/bluetooth/diag`) shows the adapter (powered, pairable, discoverable), the pairing window left, the last refused pairings and every paired device with `can_tether` (the device offers Bluetooth internet sharing). A refusal comes with a reason, shown in plain words in the wizard:

| Reason | In plain words |
|---|---|
| `window closed` | the JumpBox wasn't discoverable: tap Make discoverable first |
| `another pairing pending` | another phone was pairing at the same time |
| `no code method` | the phone asked for a PIN; cp0 only pairs by comparing a 6-digit code |
| `timed out` | nobody confirmed the code in time |
| `rejected` | the code was rejected |

Version pairing: jbweb 0.12.0 needs jumpbox 0.6.0.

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

| `wifi` | `OK <state> <ssid> <signal> <step> <to> <via> <note> [<name> <via> <signal> <age> <prio> <auto>]...` from the cache (refreshed when older than 3 s): wlan0 `off\|connecting\|up\|failed`, signal 0-100 (`-1` not in range), the via chain's step `idle\|via\|ts\|target\|back`, then each saved network (age: seconds since last used, `-1` never; prio: its `autoconnect-priority`; auto: `0`/`1` Auto-join) |
| `wifi scan` | `OK [<ssid> <signal> <secure 0\|1>]...`: in range and not saved; asks NetworkManager to rescan at most every 20 s |
| `wifi connect\|forget <ssid>`, `wifi add <ssid> [<psk>]`, `wifi via <ssid> <via>\|-` | `via` is kept in `/var/lib/jumpbox/wifi-via`; a network with a via gets `connection.autoconnect no` so NetworkManager never skips the chain. `ERR busy connecting: wait` while a chain runs |
| `wifi order <ssid>...\|-` | save the preferred order (see "Radios and auto-join"); `-` clears |
| `wifi auto <ssid> 0\|1` | a network's Auto-join |
| `radio wifi\|bt on\|off` | switch the radio; kept across reboots |
| `bt pref <mac:0\|1>...\|-` | the preferred phones, best first, each with its Auto-join |
| `autojoin` | `OK <wifi_state> <wifi_name> <bt_state> <bt_name> <hotspot_ssid>`, read-only |
| `ts` | `OK <state> <addr> <tailnet> <login_url> <err> [<name> <online> <addr>]...` from `tailscale status --json`; state `Running` (and online), `Reachable` (Running, Self offline, a peer answers pings: login server blocked), `Starting`, `NeedsLogin`, `Stopped`, `NoState`, `failed`, `missing` |
| `ts up\|down` | `tailscale up` / `down` (jumpbox is made the Tailscale operator by the package) |
| `ts login` / `ts logout` | `tailscale login`: `OK` at once, the login link then shows in `ts` / `ts info` (a failure later shows as their `err`). `tailscale logout` |
| `ts exit <peer>\|off` | use a peer as the exit node (a name or a 100.x address; a name is looked up in the last status, `ERR no such peer`), or none. LAN access stays on (`--exit-node-allow-lan-access`), so the hotspot, SSH and the Ethernet/VLAN hosts stay reachable; `off` leaves that flag as it is (it does nothing without an exit node). A peer the last status lists offline is refused: `ERR <name> is offline` |
| `ts offer-exit\|accept-routes\|accept-dns 0\|1` | the matching `tailscale set` switch (also `on` / `off`) |
| `ts hostname <name>` | the tailnet hostname: a DNS label (letters, digits and `-`, 1-63 characters, no `-` at either end; capitals become lowercase) |
| `ts serve 0\|1` | serves jbweb (port 8780) over Tailscale HTTPS; `1` answers at once |
| `ts ping <peer>` | `OK <ms> <direct\|relay> <via>`: `via` is `ip:port` when direct, else the DERP region. Answers within 5 s, so use a client timeout of 6 s or more |
| `ts info` | `OK <hostname> <exit_node\|-> <offer_exit> <accept_routes> <accept_dns> <serve> <err\|-> <dns_name\|-> [<peer> <addr> <online> <exit_capable>]...`; `-` for a switch means unknown (the prefs could not be read, `err` says why); `dns_name` is this device's MagicDNS name (for the Serve link); peer names whole, where `ts` cuts them to 23 characters; the peers of `ts`, then every other exit-capable peer, 16 in all |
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
| `wifi read` | `OK 0\|1`: whether the saved Wi-Fi profiles have been read from NetworkManager since jumpboxd started (the screen waits for `1` before it opens the Set up page on first boot) |
| `uplink` | `OK <current\|none> <order> <in_range,...\|-> <stay\|switch:<kind>> <reason>`: the kind in use, `uplink_order`, the kinds usable now, what the checker would do at its next look and why |
| `uplink order <list>` | saves `uplink_order` (normalised; `-` resets it) and applies the NetworkManager priority and route metrics. `OK <order as saved>` |
| `uplink try <kind>` | connect that kind now (`ethernet`, `wifi`, `phone-hotspot`, `phone-bt`), by the checker's own join path; `OK` once started, for Ethernet `OK` only if it is usable |
| `idle` | `OK idle` or `OK busy <what>`, what being `ssh`, `usbip`, `clients`, `shell`, `screen`, `files` or `page` (the first in use) |
| `busy <what> <secs>` | jbweb: `shell`, `screen`, `files` or `page` is in use for 1-120 s more; sent again while it lasts |
| `phone hotspot <ssid> [<psk>]` | save the phone's hotspot as NetworkManager profile `jumpbox-phone-hs` (autoconnect yes, uuid kept in `phone_hotspot`); SSID 1-32 bytes, psk 8-63 printable characters, none for an open network |
| `phone bt <mac>` | save the phone's Bluetooth tethering as profile `jumpbox-phone-bt` (PAN user), MAC kept in `phone_bt` |
| `phone forget hotspot\|bt` | delete that profile and clear its setting |

The `phone` verbs start `nmcli` and reply `OK` once it is started (a failure shows in the `wifi` note); the setting is stored only once `nmcli` succeeded. They reply `ERR busy: wait` while another change runs and until the saved Wi-Fi profiles have been read once (`wifi read`).

The `ts` verbs that change something (all `ts` lines above except `ts`, `ts info` and `ts ping`) run one at a time (`ERR busy: wait`). `up`, `down`, `login` and `serve 1` answer `OK` at once; the rest reply when tailscale finishes, up to 10 s: `OK`, or `ERR` with its last line. A later failure shows as the `err` of `ts info`: the link tailscale waited on (Serve's "enable" page, a login page) when there is one, else why. `login` and `up` may run 300 s (they can wait for a login), the rest 15 s. `ts down` and `ts logout` end a running change that nobody waits for (a waiting login, a `serve 1` waiting for Serve to be enabled) instead of answering busy. A change that worked shows in `ts info` at once.

Words in the `wifi`, `ts` and `ports` lines are bare or `"double quoted"` with `\"` and `\\` inside (SSIDs may hold spaces). Every outside command (nmcli, tailscale, amixer, the I2C scan) runs in a child with a time limit; the daemon never waits on one.

`on` and `ap on` fail with `no hotspot password: set psk first` if there is no valid password.

`status` reply: `OK ap=<0|1> routing=<0|1> busy=<0|1> ssid=<s> channel=<n> clients=<n> uplink=<wired|wifi|phone-hotspot|phone-bt|none> internet=<0|1> tailscale=<off|on|missing> profiles=<list|-> clients_list=<list|-> err=<text|->`

- `ap`/`routing` are the wanted state; `busy=1` while a batch of network changes is being applied.
- `channel` and `clients` are 0 when the hotspot is not up.
- With both `ap=0` and `routing=0` jumpboxd does no network activity at all (no internet probes, gateway pings or `iw` reads; only the one-time Tailscale route clear at start and `wlan_powersave` changes): `uplink=none internet=0` until it is turned on again, when the checks run at once. A failed Tailscale clear while off is retried at the next on. With the hotspot only (`routing=0`) eth0 is never probed, so `uplink` is never `wired`.
- `profiles` lists the active profiles as `name:vlan:addr:up|down` (`up` = gateway answered the last ping, `vlan` is a number or `native`, `addr` is `a.b.c.d/p` or `dhcp`), comma separated.
- `clients_list` (0.2.0): the hotspot clients as `<mac>@<ip>` comma separated (`ip` from the ARP table on ap0, else NM's dnsmasq leases, else `-`), `-` when none or the hotspot is not up. At most about 8 entries; `clients` has the full count.
- `tailscale`: `off` (setting off), `on`, or `missing` (setting on but `/usr/bin/tailscale` not installed).
- `err` is always last and is free text to the end of the line; `-` means none.

## Tailscale (bring your own)

JumpBox does not install Tailscale. Install it yourself (`curl -fsSL https://tailscale.com/install.sh | sh`); you can then log in from the screen's Tailscale tab (Log in shows a QR code) or with `sudo tailscale up`. The serve and login command lines (`tailscale serve --bg 8780`, `--https=443 off`, `login --timeout=300s`) still need checking on a device. Then once `sudo tailscale set --operator=jumpbox` (tailscaled lets only root or its operator run `tailscale set`, and jumpboxd runs as user `jumpbox`), then turn on Settings > Tailscale routes (`set tailscale 1`). JumpBox then runs `tailscale set --advertise-routes=<networks of the static profiles>` (a failed set is retried once a minute and shown as the status error), clears it when it stops, and sets it again at start so routes a crash left behind go away. Approve the advertised routes in the Tailscale admin console (Machines > the device > Edit route settings) each time the set of networks changes, unless your tailnet auto-approves them. Tailscale traffic enters on `tailscale0`, which the firewall allows to manage the device, and goes out the VLANs masqueraded. With Tailscale routes on, idle auto-off keeps routing and only switches the hotspot off. The Status tab shows `routes on` or `not set up`.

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
