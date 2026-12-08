#!/usr/bin/env bash
# Package jbweb (pure Python, architecture all) as a .deb.
#
#   packaging/build-deb.sh            -> dist/jbweb_<ver>_all.deb, the same for everyone (no private/ dir in it)
#                                        and, where jbweb/private exists, dist/jbweb-private_<ver>_all.deb: the add-on
#                                        only (every private/ dir, svc-extra, its polkit rule), for this exact jbweb
#
# Requires: dpkg-deb. Run in WSL/Linux.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n 's/^__version__ *= *"\([^"]*\)".*/\1/p' "$HERE/jbweb/__init__.py")"
[ -n "$VERSION" ] || { echo "no __version__" >&2; exit 1; }
# stage on the Linux filesystem: dpkg-deb rejects the 777 perms of a DrvFS (/mnt/c, /mnt/e) checkout
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
chmod 0755 "$STAGE"
OUT="$HERE/dist"
PK="$HERE/packaging"
LIB="$STAGE/usr/lib/jbweb"

mkdir -p "$LIB" "$STAGE/DEBIAN" "$OUT"
cp -r "$HERE/jbweb" "$HERE/static" "$LIB/"
# the add-on's files (jbweb/private, static/private) are jbweb-private's, below; no bytecode from this machine's
# python: postinst compiles with the target's
find "$LIB" -depth -type d \( -name private -o -name __pycache__ \) -exec rm -rf {} +
find "$LIB" -type d -exec chmod 0755 {} +
find "$LIB" -type f -exec chmod 0644 {} +
install -m 0755 "$PK/jbweb-update" "$LIB/jbweb-update"
install -m 0755 "$PK/jbweb-script" "$LIB/jbweb-script"
# cp0-tune ships here so the System page's tune scripts always find it (one source: tools/device/cp0-tune.sh)
install -D -m 0755 "$HERE/../../tools/device/cp0-tune.sh" "$STAGE/usr/sbin/cp0-tune"
install -m 0755 "$PK/jbweb-audio" "$LIB/jbweb-audio"
install -D -m 0644 "$PK/jbweb-audio.service" "$STAGE/usr/lib/systemd/user/jbweb-audio.service"
install -m 0755 "$PK/jbweb-shell" "$LIB/jbweb-shell"
install -D -m 0644 "$PK/jbweb-shell.service" "$STAGE/usr/lib/systemd/user/jbweb-shell.service"
install -m 0755 "$PK/jbweb-files" "$LIB/jbweb-files"
install -D -m 0644 "$PK/jbweb-files.service" "$STAGE/usr/lib/systemd/user/jbweb-files.service"
install -D -m 0644 "$PK/jbwebd.service" "$STAGE/usr/lib/systemd/system/jbwebd.service"
install -D -m 0644 "$PK/jbweb-update@.service" "$STAGE/usr/lib/systemd/system/jbweb-update@.service"
install -D -m 0644 "$PK/jbweb-script@.service" "$STAGE/usr/lib/systemd/system/jbweb-script@.service"
install -D -m 0644 "$PK/50-jbweb.rules" "$STAGE/usr/share/polkit-1/rules.d/50-jbweb.rules"
install -D -m 0644 "$PK/60-jbweb-uinput.rules" "$STAGE/usr/lib/udev/rules.d/60-jbweb-uinput.rules"
install -D -m 0644 "$PK/jbweb-uinput.conf" "$STAGE/usr/lib/modules-load.d/jbweb-uinput.conf"
install -D -m 0644 "$PK/jbweb-usbip.conf" "$STAGE/usr/lib/modules-load.d/jbweb-usbip.conf"
install -D -m 0644 "$PK/jbweb-usbipd.service" "$STAGE/usr/lib/systemd/system/jbweb-usbipd.service"
install -m 0755 "$PK/jbweb-ftp" "$LIB/jbweb-ftp"
install -m 0755 "$PK/jbweb-btd" "$LIB/jbweb-btd"
install -D -m 0644 "$PK/jbweb-btd.service" "$STAGE/usr/lib/systemd/system/jbweb-btd.service"
install -D -m 0644 "$PK/50-jbweb-btpan.conf" "$STAGE/usr/lib/NetworkManager/conf.d/50-jbweb-btpan.conf"
install -D -m 0644 "$PK/jbweb-ftp.service" "$STAGE/usr/lib/systemd/system/jbweb-ftp.service"
install -D -m 0644 "$PK/50-jbweb-backup.conf" "$STAGE/etc/ssh/sshd_config.d/50-jbweb-backup.conf"
install -D -m 0644 "$HERE/README.md" "$STAGE/usr/share/doc/jbweb/README.md"
install -m 0644 "$PK/copyright" "$STAGE/usr/share/doc/jbweb/copyright"
install -d -m 0755 "$STAGE/usr/bin"
printf '#!/bin/sh\nPYTHONPATH=/usr/lib/jbweb exec /usr/bin/python3 -m jbweb "$@"\n' > "$STAGE/usr/bin/jbweb"
chmod 0755 "$STAGE/usr/bin/jbweb"
install -m 0755 "$PK/postinst" "$PK/prerm" "$PK/postrm" "$STAGE/DEBIAN/"
# kept on remove (jbbackup stays confined to SFTP while it exists), gone on purge
echo /etc/ssh/sshd_config.d/50-jbweb-backup.conf >"$STAGE/DEBIAN/conffiles"

cat > "$STAGE/DEBIAN/control" <<CTL
Package: jbweb
Version: $VERSION
Architecture: all
Maintainer: elsattchmo <noreply@example.invalid>
Depends: python3 (>= 3.11), jumpbox (>= 0.3.11), polkitd, procps, usbip, kmod, mount, util-linux, openssh-server, passwd, iproute2,
 bluez, python3-dbus, python3-gi, dnsmasq-base, psmisc
Recommends: nmap, dnsutils, mtr-tiny, whois, nbtscan, fping, curl, openssl
Section: net
Priority: optional
Description: Phone-friendly web hub for the CardputerZero and its JumpBox
 jbwebd serves a password-protected web page from the CardputerZero to a
 phone or laptop on the JumpBox hotspot (or through Tailscale serve): the
 JumpBox controls, firewall, files, camera and intercom, a web shell, the
 screen mirror, serial and USB/IP sharing, Bluetooth, schedules and alerts.
 It runs as a non-root system service and changes the network only
 through jumpboxd. Python standard library only.
CTL

DEB="$OUT/jbweb_${VERSION}_all.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB"
echo "built $DEB"

# the add-on: jbweb picks it up at start (jbweb.private imports); its Services rows (svc-extra) and their polkit rule
[ -d "$HERE/jbweb/private" ] || exit 0
PSTAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE" "$PSTAGE"' EXIT
chmod 0755 "$PSTAGE"
PLIB="$PSTAGE/usr/lib/jbweb"
PDOC="$PSTAGE/usr/share/doc/jbweb-private"
mkdir -p "$PLIB/jbweb" "$PLIB/static" "$PSTAGE/DEBIAN"
cp -r "$HERE/jbweb/private" "$PLIB/jbweb/"
cp -r "$HERE/static/private" "$PLIB/static/"
find "$PLIB" -depth -type d -name __pycache__ -exec rm -rf {} +
# the jbweb version this add-on is for: jbweb skips an add-on of another version (jbweb.modules.addon); only here,
# never in the source tree (there, no stamp: always loaded)
printf 'FOR = "%s"\n' "$VERSION" >"$PLIB/jbweb/private/_for.py"
find "$PLIB" -type d -exec chmod 0755 {} +
find "$PLIB" -type f -exec chmod 0644 {} +
install -m 0644 "$PK/private/svc-extra" "$PLIB/svc-extra"
install -D -m 0644 "$PK/private/51-jbweb-private.rules" "$PSTAGE/usr/share/polkit-1/rules.d/51-jbweb-private.rules"
install -d -m 0755 "$PDOC"
# the same terms as jbweb (one file for both)
install -m 0644 "$PK/copyright" "$PDOC/copyright"
# the add-on's own notes, when the tree has them
if [ -f "$PK/private/README-private.md" ]; then install -m 0644 "$PK/private/README-private.md" "$PDOC/README.md"; fi
install -m 0755 "$PK/private/postinst" "$PSTAGE/DEBIAN/postinst"
install -m 0755 "$PK/private/prerm" "$PSTAGE/DEBIAN/prerm"
install -m 0755 "$PK/private/postrm" "$PSTAGE/DEBIAN/postrm"

cat > "$PSTAGE/DEBIAN/control" <<CTL
Package: jbweb-private
Version: $VERSION
Architecture: all
Maintainer: elsattchmo <noreply@example.invalid>
Depends: jbweb (= $VERSION)
Section: net
Priority: optional
Description: Private add-on for the jbweb web hub
 Modules and Services rows that jbweb picks up at start from
 /usr/lib/jbweb. Built for this exact jbweb version.
CTL

PDEB="$OUT/jbweb-private_${VERSION}_all.deb"
dpkg-deb --root-owner-group --build "$PSTAGE" "$PDEB"
echo "built $PDEB"
