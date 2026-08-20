#!/bin/bash
# Flash the node currently connected on the given serial port with the mesh
# firmware, then print its boot log for a few seconds so you can confirm
# which role (TX/RX) it picked and its MAC address.
#
# Usage: ./flash_bistatic.sh [/dev/ttyACM0]
#
# Requires: ESP-IDF exported into this shell (source $IDF_PATH/export.sh),
# or set IDF_EXPORT_SH below to your install's export.sh path.
set -euo pipefail

PORT="${1:-/dev/ttyACM0}"
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
FW_DIR="${IDF_PROJECT_DIR:-$REPO_ROOT/firmware/mesh_node}"

if [ -n "${IDF_EXPORT_SH:-}" ]; then
    # shellcheck source=/dev/null
    source "$IDF_EXPORT_SH" >/dev/null 2>&1
fi
if ! command -v idf.py >/dev/null 2>&1; then
    echo "idf.py not found — source your ESP-IDF export.sh first, or set IDF_EXPORT_SH." >&2
    exit 1
fi

if [ ! -w "$PORT" ]; then
    echo "No write permission on $PORT — fix with 'sudo chmod a+rw $PORT' (prompts" >&2
    echo "for your own password) or add yourself to the port's owning group" >&2
    echo "(commonly 'dialout' or 'uucp') so this stops being necessary." >&2
    exit 1
fi

cd "$FW_DIR"
echo "=== flashing $PORT from $FW_DIR ==="
idf.py -p "$PORT" flash

echo "=== boot log (5s) — look for 'ROLE = ...' and the node's MAC ==="
timeout 6 idf.py -p "$PORT" monitor 2>/dev/null | grep -aE "ROLE|got IP|bistatic|DISCONNECTED" &
sleep 6
pkill -f "idf.py.*monitor" 2>/dev/null || true
echo "=== done ==="
