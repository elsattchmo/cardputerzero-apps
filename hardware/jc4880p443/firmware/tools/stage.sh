#!/bin/sh
# Builds the P4 firmware and stages it for cydscreen's package: apps/cydscreen/firmware-bin/p4/
# (bootloader.bin, partition-table.bin, ota_data_initial.bin, firmware.bin, VERSION). Needs ESP-IDF 5.5 in the env.
set -e
HERE=$(cd "$(dirname "$0")/.." && pwd)
OUT=$(cd "$HERE/../../.." && pwd)/apps/cydscreen/firmware-bin/p4
(cd "$HERE" && idf.py build)
mkdir -p "$OUT"
cp "$HERE/build/bootloader/bootloader.bin" "$HERE/build/partition_table/partition-table.bin" \
   "$HERE/build/ota_data_initial.bin" "$OUT/"
cp "$HERE/build/cydscreen_p4.bin" "$OUT/firmware.bin"
sed -n 's/.*#define CYD_FW_VERSION "\([^"]*\)".*/\1/p' "$HERE/main/cyd.h" > "$OUT/VERSION"
echo "staged P4 firmware $(cat "$OUT/VERSION") in $OUT"
