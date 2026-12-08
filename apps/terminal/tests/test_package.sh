#!/usr/bin/env bash
# Builds the .deb into a temp dir and checks its contents. Needs dpkg-deb (and a native arm64-or-not gcc: strip works anywhere).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
D="$(mktemp -d)"; trap 'rm -rf "$D"' EXIT
DEST="$D" bash "$HERE/packaging/build-deb.sh" >/dev/null
VERSION="$(sed -n 's/.*"version": *"\([^"]*\)".*/\1/p' "$HERE/app-builder.json" | head -1)"
DEB="$D/terminal_${VERSION}_arm64.deb"
[ -f "$DEB" ] || { echo "FAIL: $DEB not built"; exit 1; }
L="$(dpkg-deb -c "$DEB")"
for p in ./usr/share/APPLaunch/bin/cpz-terminal ./usr/share/cydscreen/applications/cli.desktop \
         ./usr/share/cydscreen/applications/python.desktop ./usr/share/doc/terminal/README.md \
         ./usr/share/doc/terminal/copyright; do
  echo "$L" | grep -q " $p\$" || { echo "FAIL: $p missing"; exit 1; }
done
! echo "$L" | grep -q 'APPLaunch/applications' || { echo "FAIL: cp0's own menu must stay untouched"; exit 1; }
echo "$L" | grep -q '^-rwxr-xr-x root/root .*bin/cpz-terminal$' || { echo "FAIL: binary not 0755 root"; exit 1; }
[ "$(dpkg-deb -f "$DEB" Package)" = terminal ] || { echo "FAIL: Package"; exit 1; }
[ "$(dpkg-deb -f "$DEB" Version)" = "$VERSION" ] || { echo "FAIL: Version"; exit 1; }
[ "$(dpkg-deb -f "$DEB" Depends)" = libc6 ] || { echo "FAIL: Depends"; exit 1; }
# a sentence from each shipped licence text, not just its label
for w in "Redistributions in binary form must reproduce" "Permission is hereby granted, free of charge, to any person obtaining a copy" "Required Notice: Copyright (c) 2026 elsattchmo" "Bitstream Vera" "Adafruit"; do
  dpkg-deb --fsys-tarfile "$DEB" | tar -xO ./usr/share/doc/terminal/copyright | grep -q "$w" || { echo "FAIL: copyright lacks: $w"; exit 1; }
done
echo "test_package: OK"
