#!/bin/sh
# Builds the cydscreen .deb ON THE CARDPUTERZERO (native gcc; the PC's WSL isn't needed):
#   cyd.ps1 package     (copies the sources to the device, runs this, brings the .deb back to dist/)
# The package: the CYD Screen app (APPLaunch), the cydscreen service (a systemd user unit, runs as the user), docs.
set -eu

HERE="$(cd "$(dirname "$0")/.." && pwd)"   # apps/cydscreen
# Optional Linux cross build with the ARM64 GNU toolchain.
if [ "${CROSS_COMPILE:-}" = aarch64-linux-gnu- ]; then
    export CC=aarch64-linux-gnu-gcc
    STRIP=aarch64-linux-gnu-strip
else
    [ "$(uname -m)" = aarch64 ] || { echo "build-deb.sh: run on arm64 or set CROSS_COMPILE=aarch64-linux-gnu-" >&2; exit 1; }
    export CC=gcc
    STRIP=strip
fi
VERSION="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$HERE/app-builder.json" | head -1)"
make -B -C "$HERE/app" LP="$HERE/../linkprobe/src" VERSION="$VERSION" >/dev/null
make -B -C "$HERE/screens" LP="$HERE/../linkprobe/src" VERSION="$VERSION" all >/dev/null   # cpzs-slot, cyd-launcher

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
chmod 0755 "$STAGE"
install -D -m 0755 "$HERE/app/cydscreen-app" "$STAGE/usr/share/APPLaunch/bin/cydscreen-app"
install -D -m 0644 "$HERE/packaging/cydscreen.desktop" "$STAGE/usr/share/APPLaunch/applications/cydscreen.desktop"
install -D -m 0644 "$HERE/packaging/cydscreen.png" "$STAGE/usr/share/APPLaunch/share/images/cydscreen.png"
# the stock menu's built-in Store and Calculator, as .desktop files of our own (APPLaunch's directory is never written to)
for a in store calculator cp0menu; do install -D -m 0644 "$HERE/packaging/applications/$a.desktop" "$STAGE/usr/share/cydscreen/applications/$a.desktop"; done
install -D -m 0644 "$HERE/host/cydscreen.py" "$STAGE/usr/lib/cydscreen/cydscreen.py"
install -D -m 0644 "$HERE/host/p4stream.py" "$STAGE/usr/lib/cydscreen/p4stream.py"
"$CC" -Wall -Wextra -O3 -fPIC -shared "$HERE/host/p4jpeg.c" -o "$STAGE/usr/lib/cydscreen/p4jpeg.so"
chmod 0644 "$STAGE/usr/lib/cydscreen/p4jpeg.so"
install -D -m 0644 "$HERE/host/cydvideo.py" "$STAGE/usr/lib/cydscreen/cydvideo.py"
install -D -m 0644 "$HERE/host/cydbar.py" "$STAGE/usr/lib/cydscreen/cydbar.py"
install -D -m 0644 "$HERE/host/cydtop.py" "$STAGE/usr/lib/cydscreen/cydtop.py"
install -D -m 0644 "$HERE/host/cydhome.py" "$STAGE/usr/lib/cydscreen/cydhome.py"
install -D -m 0644 "$HERE/host/cydbig.py" "$STAGE/usr/lib/cydscreen/cydbig.py"
install -D -m 0644 "$HERE/host/cydmaze.py" "$STAGE/usr/lib/cydscreen/cydmaze.py"
install -D -m 0644 "$HERE/host/cydcast.py" "$STAGE/usr/lib/cydscreen/cydcast.py"
install -D -m 0644 "$HERE/packaging/cydscreen.service" "$STAGE/usr/lib/systemd/user/cydscreen.service"
install -D -m 0644 "$HERE/packaging/cydscreen.tmpfiles" "$STAGE/usr/lib/tmpfiles.d/cydscreen.conf"   # the service's app.sock
# two screens: the slot helper (0750 here; postinst makes it 4750 root:cydnet once the group exists), our launcher, the
# virtual-screen module's sources (built on the device, for each kernel) and the runtime dir
install -D -m 0750 "$HERE/screens/cpzs-slot" "$STAGE/usr/lib/cydscreen/cpzs-slot"
install -D -m 0755 "$HERE/screens/cyd-launcher" "$STAGE/usr/lib/cydscreen/cyd-launcher"
install -D -m 0644 "$HERE/screens/kmod/cpzvfb.c" "$STAGE/usr/src/cpzvfb-$VERSION/cpzvfb.c"
install -D -m 0644 "$HERE/screens/kmod/cpzvfb_modes.h" "$STAGE/usr/src/cpzvfb-$VERSION/cpzvfb_modes.h"
install -D -m 0644 "$HERE/screens/kmod/Kbuild" "$STAGE/usr/src/cpzvfb-$VERSION/Kbuild"
sed "s/@VERSION@/$VERSION/" "$HERE/packaging/cydscreen-vfb.build" > "$STAGE/cydscreen-vfb-build.tmp"
install -D -m 0755 "$STAGE/cydscreen-vfb-build.tmp" "$STAGE/usr/lib/cydscreen/cydscreen-vfb-build"
rm "$STAGE/cydscreen-vfb-build.tmp"
install -D -m 0755 "$HERE/packaging/cydscreen-vfb.kernel-hook" "$STAGE/etc/kernel/postinst.d/cydscreen-vfb"
# the same hook when the headers arrive after the kernel image (apt does not order them)
install -D -m 0755 "$HERE/packaging/cydscreen-vfb.kernel-hook" "$STAGE/etc/kernel/header_postinst.d/cydscreen-vfb"
install -D -m 0644 "$HERE/packaging/60-cydscreen-p4.rules" "$STAGE/usr/lib/udev/rules.d/60-cydscreen-p4.rules"   # the P4 board's bulk interface
install -D -m 0644 "$HERE/packaging/cydscreen-top.tmpfiles" "$STAGE/usr/lib/tmpfiles.d/cydscreen-top.conf"
install -D -m 0644 "$HERE/README.md" "$STAGE/usr/share/doc/cydscreen/README.md"
install -D -m 0644 "$HERE/packaging/copyright" "$STAGE/usr/share/doc/cydscreen/copyright"
"$STRIP" "$STAGE/usr/share/APPLaunch/bin/cydscreen-app" "$STAGE/usr/lib/cydscreen/cpzs-slot" "$STAGE/usr/lib/cydscreen/cyd-launcher"
# the CYD firmware, built on the PC for every board (cyd.ps1 package stages it in firmware-bin/): the app flashes it
FW="$HERE/firmware-bin"
[ -s "$FW/VERSION" ] || { echo "build-deb.sh: no firmware in $FW (cyd.ps1 package builds it)" >&2; exit 1; }
install -D -m 0644 "$FW/VERSION" "$STAGE/usr/share/cydscreen/firmware/VERSION"
for b in cyd2usb cyd2usb-ili cyd; do
  for f in bootloader.bin partitions.bin boot_app0.bin firmware.bin; do
    install -D -m 0644 "$FW/$b/$f" "$STAGE/usr/share/cydscreen/firmware/$b/$f"
  done
done
# the ESP32-P4 board (hardware/jc4880p443/firmware/tools/stage.sh puts it in firmware-bin/p4): its own line and VERSION
if [ -s "$FW/p4/VERSION" ]; then
  for f in VERSION bootloader.bin partition-table.bin ota_data_initial.bin firmware.bin; do
    install -D -m 0644 "$FW/p4/$f" "$STAGE/usr/share/cydscreen/firmware/p4/$f"
  done
fi

mkdir -p "$STAGE/DEBIAN"
cat > "$STAGE/DEBIAN/control" <<EOF
Package: cydscreen
Version: $VERSION
Architecture: arm64
Maintainer: elsattchmo <noreply@example.invalid>
Depends: libc6, python3, linux-headers-rpi-v8 | linux-headers-rpi-2712, make, gcc, python3-cairo, fonts-dejavu-core, libusb-1.0-0
Recommends: python3-pil, python3-numpy, esptool, ffmpeg
Section: misc
Priority: optional
Description: Cheap Yellow Display as a second screen for CardputerZero
 Mirrors, extends or swaps the screen onto an ESP32-2432S028 over USB or the Grove
 port, with touch keys, backlight and deep-sleep control. The CYD Screen app sets
 it up; the cydscreen service (a systemd user unit) does the work. The CYD firmware
 ships in the package: the app puts it on the CYD (over its link, or over USB).
 Also the pieces for a second desktop on the CYD: the cpzvfb virtual-screen module (built
 here for each kernel, loaded from the first Apps-mode start until reboot), cpzs-slot and cyd-launcher.
EOF

# The user who runs the launcher (pi): the service is a user unit of theirs.
cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
U=pi
# group cydnet (name kept from the dropped cyd0 work): pi's service owns /run/cydscreen/app.sock and jbweb drives
# the CYD through it. A new member gets the group at its next login: restart jbweb (or reboot) after the first install.
getent group cydnet >/dev/null || groupadd --system cydnet
for m in pi jbweb; do
  if id "$m" >/dev/null 2>&1; then usermod -a -G cydnet "$m"; fi
done
# left by 0.10.x/0.11.0 (cyd0, dropped): jumpboxd no longer needs the group, and the relay's runtime dir is stale
if id -nG jumpbox 2>/dev/null | grep -qw cydnet; then gpasswd -d jumpbox cydnet >/dev/null || true; fi
rm -rf /run/cydscreen-net
[ -d /run/systemd/system ] && systemctl daemon-reload || true
systemd-tmpfiles --create cydscreen.conf cydscreen-top.conf || true   # /run/cydscreen (0750 pi:cydnet), /run/cydscreen-top; also made at every boot
# the slot helper: setuid root, runnable by group cydnet only. The archive ships it 0750 so it is never setuid
# with the wrong group.
chgrp cydnet /usr/lib/cydscreen/cpzs-slot
chmod 4750 /usr/lib/cydscreen/cpzs-slot
# the P4 board's USB bulk interface: group plugdev (pi is in it) may open it, also if it is plugged in now
udevadm control --reload-rules && udevadm trigger --subsystem-match=usb --attr-match=idVendor=303a || true
# the virtual screen: built for the running kernel (the kernel hook does later ones); a failure only warns
/usr/lib/cydscreen/cydscreen-vfb-build "$(uname -r)" || echo "cydscreen: warning: could not build the virtual screen; Apps mode will say it isn't available" >&2
unload_vfb() {   # up to 5 s for the slot's last fd to close; still in use -> the old build stays until reboot
  for _ in 1 2 3 4 5; do
    [ -e /sys/module/cpzvfb ] || return 0
    rmmod cpzvfb 2>/dev/null && return 0
    sleep 1
  done
  echo "cydscreen: the old virtual screen is still in use; reboot to load the new one" >&2
}
if id "$U" >/dev/null 2>&1 && [ -d "/run/user/$(id -u $U)" ]; then
  as_user() { runuser -u "$U" -- env XDG_RUNTIME_DIR="/run/user/$(id -u $U)" "$@"; }
  as_user systemctl --user daemon-reload || true
  if [ "$1" = configure ] && [ -z "${2:-}" ]; then
    as_user systemctl --user enable --now cydscreen.service || true   # first install: on, and at boot
  else
    # upgrade: the new version. cpzs-slot keeps an already-loaded cpzvfb, so the old build is unloaded
    # while the service (the only user of it) is stopped
    if as_user systemctl --user -q is-active cydscreen.service; then
      as_user systemctl --user stop cydscreen.service || true
      unload_vfb
      as_user systemctl --user start cydscreen.service || true
    else
      unload_vfb   # not running: drop the old build so Apps mode loads the new one
    fi
  fi
else
  unload_vfb
fi
pkill -f /usr/share/APPLaunch/bin/M5CardputerZero-APPLaunch >/dev/null 2>&1 || true   # rescan the apps
EOF
cat > "$STAGE/DEBIAN/preinst" <<'EOF'
#!/bin/sh
set -e
# upgrading from 0.10.x/0.11.0: cydscreen-net (cyd0, dropped) was a system service; stop it while its unit still exists
if [ "$1" = upgrade ] && [ -d /run/systemd/system ] && [ -e /usr/lib/systemd/system/cydscreen-net.service ]; then
  systemctl disable --now cydscreen-net.service || true
fi
EOF
cat > "$STAGE/DEBIAN/prerm" <<'EOF'
#!/bin/sh
set -e
U=pi
if [ "$1" = remove ] && id "$U" >/dev/null 2>&1 && [ -d "/run/user/$(id -u $U)" ]; then
  runuser -u "$U" -- env XDG_RUNTIME_DIR="/run/user/$(id -u $U)" systemctl --user disable --now cydscreen.service || true
fi
if [ "$1" = remove ]; then
  rm -f /lib/modules/*/updates/cpzvfb.ko
  depmod -a || true
fi
EOF
chmod 0755 "$STAGE/DEBIAN/preinst" "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/prerm"

mkdir -p "$HERE/dist"
DEB="$HERE/dist/cydscreen_${VERSION}_arm64.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB" >/dev/null
echo "built $DEB"
