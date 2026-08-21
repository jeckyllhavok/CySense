#!/usr/bin/env bash
# Walk-around flasher: carry a laptop node to node, plug an ESP in, and it gets
# detected, matched to a label by its MAC, and flashed in place — no dismounting,
# no carrying nodes to the workstation. Needs only:  pip install esptool  (no IDF).
#
#   ./flash_walk.sh [mesh_node_merged.bin]
#
# Flow: plug in -> flash runs -> beep + "OK <label> [n/N]" -> unplug -> next one.
# A node already flashed (by MAC) is skipped if you plug it back in.
#
# Build the merged image first with firmware/mesh_node/build_merged.sh, then copy
# mesh_node_merged.bin + this script to the laptop.
set -uo pipefail

CHIP=esp32s3
BAUD=921600
BIN="${1:-mesh_node_merged.bin}"
ESPTOOL="python -m esptool"

[ -f "$BIN" ] || { echo "firmware not found: $BIN  (run build_merged.sh, then copy it here)"; exit 1; }
$ESPTOOL version >/dev/null 2>&1 || { echo "esptool missing:  pip install esptool"; exit 1; }

# EDIT ME: map each node's MAC suffix (last 2 bytes of the STA MAC, lower-case, no
# colon) to a label so the walk-around tells you which node you just flashed and
# keeps a checklist. Get a MAC with `esptool.py read_mac` or from the boot log.
declare -A LABEL=(
  [1111]="node-A [TX]"
  [2222]="node-B [TX]"
  [3333]="node-C"
  [4444]="node-D"
)
ORDER=(1111 2222 3333 4444)
declare -A DONE=()

ports(){ ls /dev/ttyACM* /dev/ttyUSB* 2>/dev/null || true; }

checklist(){
  local miss=""
  for k in "${ORDER[@]}"; do [ -n "${DONE[$k]:-}" ] || miss="$miss ${LABEL[$k]%% *}"; done
  if [ -n "$miss" ]; then echo "   still to do:$miss   [${#DONE[@]}/${#ORDER[@]}]";
  else echo "   * all ${#ORDER[@]} flashed — done."; fi
}

echo "---------- walk-around flasher ----------"
echo "firmware: $BIN"
echo "Plug in an ESP. (Ctrl-C to stop.)"
prev="$(ports)"

while true; do
  cur="$(ports)"
  new=""
  for p in $cur; do echo "$prev" | grep -qx "$p" || new="$p"; done

  if [ -n "$new" ]; then
    sleep 1.2   # let USB-CDC enumerate
    mac=$($ESPTOOL --chip $CHIP -p "$new" read_mac 2>/dev/null \
          | grep -oE '([0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}' | head -1 | tr 'A-F' 'a-f')
    macnc="${mac//:/}"; suf="${macnc: -4}"
    label="${LABEL[$suf]:-UNKNOWN ($mac)}"
    echo
    echo "+- $new    MAC ${mac:-?}    ->  $label"

    if [ -n "${DONE[$suf]:-}" ]; then
      echo "+- skip: $label already flashed."
    elif $ESPTOOL --chip $CHIP -p "$new" -b $BAUD --before default_reset --after hard_reset \
                  write_flash 0x0 "$BIN"; then
      [ -n "$suf" ] && DONE[$suf]=1
      printf '\a'
      echo "+- OK $label flashed."
      checklist
    else
      echo "+- FAILED on $label — plug it in again."
    fi

    while ports | grep -qx "$new"; do sleep 0.4; done   # wait for unplug
    echo "   ($new unplugged)"
  fi

  prev="$cur"
  sleep 0.4
done
