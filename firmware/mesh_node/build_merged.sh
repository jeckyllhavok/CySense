#!/usr/bin/env bash
# Build the firmware and pack a single merged .bin you can flash over USB with
# nothing but esptool — handy for flashing already-mounted nodes from a laptop
# that doesn't have the full ESP-IDF installed (see ../../scripts/flash_walk.sh).
#
#   ./build_merged.sh
#
# Output: mesh_node_merged.bin  (gitignored) — copy it + flash_walk.sh to the laptop.
# Requires ESP-IDF exported into this shell (source $IDF_PATH/export.sh).
set -euo pipefail
cd "$(dirname "$0")"

command -v idf.py >/dev/null || { echo "idf.py not found — source your ESP-IDF export.sh first."; exit 1; }

# Regenerate sdkconfig from sdkconfig.defaults so the new partition table + flash
# size take effect (defaults were saved with save-defconfig, so nothing is lost).
rm -f sdkconfig
idf.py set-target esp32s3
idf.py build

cd build
# merge_bin reads the exact offsets (bootloader/partition-table/ota_data/app) from flash_args.
python -m esptool --chip esp32s3 merge_bin -o ../mesh_node_merged.bin @flash_args
cd ..

echo
ls -la mesh_node_merged.bin
echo "-> Done. Copy mesh_node_merged.bin + ../../scripts/flash_walk.sh to the laptop."
