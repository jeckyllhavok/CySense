# mesh_node firmware

ESP-IDF project for the CSI mesh nodes. One firmware image, flashed
identically to every node — each node decides its own role (TX beacon
sender or RX/CSI receiver) from its own MAC address at boot. See
`docs/ARCHITECTURE.md` in the repo root for why this shape (a few dedicated
senders, many receivers) rather than every node sending and receiving.

Built against **ESP-IDF v5.4**, target `esp32s3` (tested on ESP32-S3-based
dev boards; other CSI-capable ESP32 variants should work with the same
target change, untested).

## Build

```bash
. $IDF_PATH/export.sh
idf.py set-target esp32s3

# credentials — copy the example and fill in your own values, or provision
# via NVS namespace "csi_cfg" instead (see the comment at the top of
# main/app_main.c) if you'd rather not bake WiFi creds into the binary
cp main/wifi_creds.h.example main/wifi_creds.h
$EDITOR main/wifi_creds.h

# node roles — replace the placeholder MAC suffixes with your own TX nodes'
$EDITOR main/app_main.c   # edit TX_SUFFIX near the top

idf.py build
```

## Flash

```bash
idf.py -p /dev/ttyACM0 flash
```

or use `scripts/flash_bistatic.sh <port>` from the repo root, which also
prints the boot log so you can confirm the node picked up the role you
expected.

**Finding a node's own MAC** (to fill in `TX_SUFFIX`): flash it once with
any placeholder, read the boot log line `ROLE = ... mac=XX:XX:XX:XX:XX:XX`,
or run `esptool.py --port /dev/ttyACM0 read_mac` before flashing anything.

## Key parameters (top of `main/app_main.c`)

| define | meaning |
|---|---|
| `MESH_CHANNEL` | fixed WiFi channel every node associates on. **Must match across your whole home** — see docs/JOURNEY.md, "The channel bug," for what happens when two access points sit on different channels. |
| `SEND_FREQ_HZ` | TX beacon rate. 20Hz is enough for motion; 50Hz gives cleaner per-link SNR for breathing detection at the cost of more airtime. |
| `TX_SUFFIX` | which nodes (by MAC suffix) take the TX role. Everything else defaults to RX. |

`esp_wifi_set_max_tx_power(84)` is always set to hardware maximum — there is
no equivalent RX-sensitivity knob to raise (AGC is automatic, not
software-adjustable), so TX power, antenna orientation, and placement do
all the remaining work. See `docs/HARDWARE.md`.
