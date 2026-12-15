#!/bin/bash
# Run as the normal Cardputer user from a directory with p4spi.py and p4jpeg.so.
set -eu
cd "$(dirname "$0")"
status="${XDG_CACHE_HOME:-$HOME/.cache}/cydscreen/status"
systemctl --user is-active --quiet cydscreen
if ! grep -qx 'wifi_state=connected' "$status"; then
    echo "P4 not joined. Check CYD Screen > Connection, wake it and retry." >&2
    exit 1
fi
grep -E '^(wifi_state|wifi_rssi|cyd_ip)=' "$status"
peer=$(python3 -c 'import cydscreen as cy; s=cy.Settings();s.load();print(s.get("cyd_ip"))')
ip route get "$peer" | grep 'dev ap0' || { echo 'Expected a direct hotspot route' >&2; exit 1; }
clip=$(mktemp)
trap 'rm -f -- "$clip"' EXIT
ffmpeg -v error -y -f lavfi -i testsrc2=size=800x480:rate=30 -frames:v 30 \
    -pix_fmt rgb565le -f rawvideo "$clip"
python3 p4spi.py --repeat-raw "$clip" --count 30
restore() {
    systemctl --user start cydscreen
    rm -f -- "$clip"
    systemctl --user is-active cydscreen
}
trap restore EXIT
systemctl --user stop cydscreen
failed=0
trial() {
    timeout 45 python3 -u p4spi.py --wifi "$@" || { echo "Failed trial $*" >&2; failed=1; }
    sleep 1
}
for w in 2 4 1; do
    trial --window "$w" --repeat-raw "$clip" --count 90
done
for q in 60 85; do
    trial --window 4 --quality "$q" --repeat-raw "$clip" --count 90
done
trial --window 4 --count 90
exit "$failed"
