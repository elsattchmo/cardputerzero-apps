#!/usr/bin/env bash
# Build cpz-terminal natively (on cp0) and package it as terminal_<ver>_arm64.deb. The only menu entries are two
# tiles on the CYD's grid (cydscreen's extras dir); cp0's own menu already has CLI and Python.
#   packaging/build-deb.sh            -> $DEST (default ~)/terminal_<ver>_arm64.deb
set -euo pipefail

HERE="$(cd "$(dirname "$0")/.." && pwd)"
VERSION="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$HERE/app-builder.json" | head -1)"
OUT="${DEST:-$HOME}"
# Stage on a Linux filesystem: on /mnt/<drive> (WSL) every file is 0777 and dpkg-deb refuses it.
STAGE="$(mktemp -d)"; trap 'rm -rf "$STAGE"' EXIT
chmod 0755 "$STAGE"

make -C "$HERE" all >&2
B="$STAGE/usr/share/APPLaunch/bin" X="$STAGE/usr/share/cydscreen/applications" D="$STAGE/usr/share/doc/terminal"
mkdir -p "$B" "$X" "$D" "$STAGE/DEBIAN" "$OUT"
install -m 0755 -s "$HERE/cpz-terminal" "$B/cpz-terminal"
install -m 0644 "$HERE/packaging/cli.desktop" "$HERE/packaging/python.desktop" "$X/"
install -m 0644 "$HERE/README.md" "$D/"
install -m 0644 "$HERE/packaging/copyright" "$D/copyright"

cat > "$STAGE/DEBIAN/control" <<CTL
Package: terminal
Version: $VERSION
Architecture: arm64
Maintainer: elsattchmo <noreply@example.invalid>
Depends: libc6
Section: utils
Priority: optional
Description: Terminal (bash, python3) for the CardputerZero's CYD second screen
 A VT terminal on the framebuffer. Adds CLI and Python tiles to the CYD grid.
CTL

DEB="$OUT/terminal_${VERSION}_arm64.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB" >&2
echo "built $DEB"
