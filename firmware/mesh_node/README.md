# mesh_node firmware

ESP-IDF project for the CSI mesh nodes. One firmware image, flashed
identically to every node — each node decides its own role (TX beacon
sender or RX/CSI receiver) at boot: from an NVS setting if you've set one
over the air, otherwise from its own MAC address. See `docs/ARCHITECTURE.md`
in the repo root for why this shape (a few dedicated senders, many
receivers) rather than every node sending and receiving.

Nodes support **over-the-air updates and live reconfiguration** (dual-OTA
partition table, rollback, a UDP command listener) so you can change roles,
retune the beacon rate, and push new firmware without touching the hardware
once it's mounted — see "Over-the-air updates & config" below.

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

### Flashing already-mounted nodes from a laptop

Once nodes are on the wall, dismounting each one to reach the workstation is
the annoying part. Two helpers make the first (USB) flash a walk-around:

```bash
# on the machine with ESP-IDF: build once and pack a single flashable image
firmware/mesh_node/build_merged.sh          # -> mesh_node_merged.bin

# copy mesh_node_merged.bin + scripts/flash_walk.sh to a laptop
# (the laptop needs only `pip install esptool`, no ESP-IDF), then:
scripts/flash_walk.sh                        # plug a node in -> auto-flash + beep
```

`flash_walk.sh` watches for a serial device, matches it to a label by its
MAC, flashes it, and keeps a checklist so you know which nodes are done.
After this first OTA-capable image is on every node, all later updates go
over the air.

## Over-the-air updates & config

The partition table (`partitions.csv`) is a **dual-OTA** layout for a 16 MB
flash (two app slots + rollback). `build_merged.sh` / `flash_walk.sh` above
lay down that layout over USB once; everything after that is wireless.

Each node runs a small command listener on **UDP :5008**. Drive it with
`scripts/mesh_cfg.py` from anything on the same LAN:

```bash
scripts/mesh_cfg.py ping <node-ip>                 # -> role / beacon rate / fw version
scripts/mesh_cfg.py role <node-ip> tx|rx|auto      # persist role in NVS, node reboots
scripts/mesh_cfg.py hz   <node-ip> 33              # persist beacon rate, node reboots
scripts/mesh_cfg.py ota  <node-ip> http://<server>:8000/mesh_node.bin
```

- **Roles and rate are just NVS keys** (`role`, `tx_hz`) that override the
  compiled MAC-suffix default. So changing which nodes are senders — e.g. to
  compare sender geometries — is a config push, not a re-flash. `scripts/sweep.py`
  automates exactly that: it cycles through candidate sender sets, measures the
  per-link coverage of each **back-to-back** (same radio conditions), and ranks
  them.
- **OTA** pulls an image over HTTP(S) (serve `build/mesh_node.bin` from any
  web server) and **auto-rolls-back** if the new image can't re-associate to
  WiFi — so a bad push can't brick a node you can't easily reach.
- Discovery is unicast by node IP. Broadcast ping works only where the AP
  forwards subnet broadcasts to WiFi clients (many, e.g. FritzBox, don't); the
  server already knows every RX node's IP from the source of its CSI stream,
  and `sweep.py` resolves the rest by ARP.

## Key parameters (top of `main/app_main.c`)

| define | meaning |
|---|---|
| `MESH_CHANNEL` | fixed WiFi channel every node associates on. **Must match across your whole home** — see docs/JOURNEY.md, "The channel bug," for what happens when two access points sit on different channels. |
| `SEND_FREQ_HZ` | default TX beacon rate; the NVS key `tx_hz` overrides it per node. 20Hz is enough for motion; 50Hz gives cleaner per-link SNR for breathing at the cost of more airtime. With N senders on one channel, keep N × rate roughly constant (e.g. 3 senders at ~33Hz) so you don't self-congest. |
| `TX_SUFFIX` | fallback list of which nodes (by MAC suffix) take the TX role, used only when the NVS `role` key isn't set. Once you assign roles over the air you never edit this again. |
| `CMD_PORT` | UDP port (5008) of the config-over-air command listener. |

`esp_wifi_set_max_tx_power(84)` is always set to hardware maximum — there is
no equivalent RX-sensitivity knob to raise (AGC is automatic, not
software-adjustable), so TX power, antenna orientation, and placement do
all the remaining work. See `docs/HARDWARE.md`.
