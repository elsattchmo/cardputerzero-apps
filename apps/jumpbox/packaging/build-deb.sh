#!/usr/bin/env bash
# Cross-build JumpBox for the CardputerZero and package it as a .deb:
# screen app in the APPLaunch layout, jumpboxd as a non-root system service.
#
#   packaging/build-deb.sh            -> dist/jumpbox_<ver>_arm64.deb
#                                        and, where src/private exists, dist/jumpbox-private_<ver>_arm64.deb: the
#                                        add-ons only (/usr/lib/jumpbox/plugins and its screen/), for this exact jumpbox
#
# Requires: cmake, ninja (or make), crossbuild-essential-arm64, dpkg-deb.
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$HERE/app-builder.json" | head -1)"
BUILD="${BUILD:-$HOME/build/jb-aarch64}"   # off DrvFS for speed
# stage on the Linux filesystem: dpkg-deb rejects the 777 perms of a DrvFS (/mnt/c, /mnt/e) checkout
STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
chmod 0755 "$STAGE"
OUT="$HERE/dist"
PK="$HERE/packaging"

cmake -S "$HERE" -B "$BUILD" -DCMAKE_BUILD_TYPE=Release \
  -DCMAKE_TOOLCHAIN_FILE="$HERE/../linkprobe/cmake/aarch64-linux-gnu.cmake" \
  -DJB_BACKEND=fbdev -DJB_TESTS=OFF -DCMAKE_INSTALL_PREFIX=/usr
cmake --build "$BUILD" -j"$(nproc)"

DESTDIR="$STAGE" cmake --install "$BUILD" --strip --component Unspecified   # the add-ons are component "private"
install -D -m 0644 "$PK/dnsmasq-jumpbox.conf" "$STAGE/etc/dnsmasq.d/jumpbox.conf"
install -D -m 0755 "$PK/jumpbox-names" "$STAGE/usr/lib/jumpbox/jumpbox-names"
install -D -m 0644 "$PK/40-cp0-harden.conf" "$STAGE/etc/ssh/sshd_config.d/40-cp0-harden.conf"
install -D -m 0644 "$PK/90-jumpbox-zram.conf" "$STAGE/etc/sysctl.d/90-jumpbox-zram.conf"
install -D -m 0644 "$PK/jumpbox-cpufreq.conf" "$STAGE/usr/lib/tmpfiles.d/jumpbox-cpufreq.conf"
install -D -m 0644 "$PK/71-jumpbox-rfkill.rules" "$STAGE/usr/lib/udev/rules.d/71-jumpbox-rfkill.rules"
install -D -m 0644 "$HERE/README.md" "$STAGE/usr/share/doc/jumpbox/README.md"
install -m 0644 "$PK/copyright" "$STAGE/usr/share/doc/jumpbox/copyright"
mkdir -p "$STAGE/DEBIAN" "$OUT"
install -m 0755 "$PK/postinst" "$PK/prerm" "$PK/postrm" "$STAGE/DEBIAN/"

cat > "$STAGE/DEBIAN/control" <<EOF
Package: jumpbox
Version: $VERSION
Architecture: arm64
Maintainer: elsattchmo <noreply@example.invalid>
Depends: libc6, network-manager, nftables, polkitd, iw
Section: net
Priority: optional
Description: Wi-Fi hotspot that routes into VLANs, for CardputerZero
 jumpboxd (non-root system service) runs a WPA2 hotspot on ap0 beside the
 station link and routes its clients into VLAN profiles on the wired port;
 the jumpbox screen app controls it. Also an always-on firewall guard for
 the device (zones, a port matrix, timed FTP and USB/IP openings, SSH rate
 limit and bans), sshd hardening and an SFTP-only listener on port 2222.
EOF

DEB="$OUT/jumpbox_${VERSION}_arm64.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB"
echo "built $DEB"

[ -d "$HERE/src/private" ] || exit 0
PSTAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE" "$PSTAGE"' EXIT
chmod 0755 "$PSTAGE"
DESTDIR="$PSTAGE" cmake --install "$BUILD" --strip --component private
install -D -m 0644 "$PK/private/README-private.md" "$PSTAGE/usr/share/doc/jumpbox-private/README.md"
install -m 0644 "$PK/copyright" "$PSTAGE/usr/share/doc/jumpbox-private/copyright"
mkdir -p "$PSTAGE/DEBIAN"
install -m 0755 "$PK/private/postinst" "$PSTAGE/DEBIAN/postinst"
install -m 0755 "$PK/private/postrm" "$PSTAGE/DEBIAN/postrm"
cat > "$PSTAGE/DEBIAN/control" <<EOF
Package: jumpbox-private
Version: $VERSION
Architecture: arm64
Maintainer: elsattchmo <noreply@example.invalid>
Depends: jumpbox (= $VERSION)
Section: net
Priority: optional
Description: Private add-ons for JumpBox
 Add-ons that jumpboxd and the jumpbox screen app load from
 /usr/lib/jumpbox/plugins. Built for this exact jumpbox version.
EOF
PDEB="$OUT/jumpbox-private_${VERSION}_arm64.deb"
dpkg-deb --root-owner-group --build "$PSTAGE" "$PDEB"
echo "built $PDEB"
