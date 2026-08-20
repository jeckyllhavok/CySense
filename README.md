# CSI Home Sensing

Whole-home presence, motion and breathing detection from WiFi Channel State
Information (CSI), using a small mesh of ESP32-S3 boards — no cameras, no
microphones, no wearables. Built over about two weeks as a homelab project,
documented here including the parts that didn't work, because those turned
out to be the more useful half of the story (see [docs/JOURNEY.md](docs/JOURNEY.md)).

## What this actually does (and doesn't)

CSI sensing has a credibility problem: a lot of projects (including some
this one is built on top of) ship an ML "presence" or "pose" layer whose
accuracy doesn't reproduce outside a demo. This repo tries hard not to do
that — every claim below was measured against a real occupancy ground truth,
not eyeballed.

| Capability | Status | Evidence |
|---|---|---|
| Motion detection & rough localization | **Works** | RTI walk-test tracks a person room-to-room; empty-house false-positive rate ~0% after baseline calibration |
| Presence while moving | **Works** | follows directly from motion detection |
| Breathing / stillness detection, **one dedicated bistatic link** | **Works** | matched a hand-counted breath rate (17 counted vs. ~19/min measured); a second, independent link agreed |
| Binary "someone is in this zone" from breathing, **calibrated** | **Works** | parameters tuned against a 15-minute real empty-house recording; 0% false positives on that data |
| Breathing-based **localization across a whole home** (which room, from a full N-to-N mesh) | **Does not work reliably** | 27-minute continuous test: occupied zones detected no more often than empty ones (near chance) |
| Multi-person breathing separation | **Unreliable** | two people in one bed interfere; only occasionally separable by link geometry |

The short version: **motion sensing generalizes across the whole home out of
the box. Breathing/stillness sensing only becomes reliable once you give it
a short, dedicated, well-aimed link across the specific spot you care about**
(a bed, a sofa) — not as a byproduct of a general-purpose mesh. See
[docs/RESULTS.md](docs/RESULTS.md) for the numbers behind every row above,
and [docs/JOURNEY.md](docs/JOURNEY.md) for how that conclusion was reached
the hard way (an RF-tomography approach that looked promising for days
before a proper long-run test killed it).

## How it works, in one picture

```mermaid
flowchart LR
    subgraph Mesh["ESP32-S3 nodes (per-node role by MAC)"]
        TX1[TX beacon] -.ESP-NOW.-> RX1[RX node]
        TX1 -.ESP-NOW.-> RX2[RX node]
        TX2[TX beacon] -.ESP-NOW.-> RX1
        TX2 -.ESP-NOW.-> RX2
    end
    RX1 -- UDP CSI --> Server
    RX2 -- UDP CSI --> Server
    subgraph Server["Server (e.g. Raspberry Pi)"]
        Motion[Motion / RTI solver]
        Breath[Breathing presence detector]
        Fusion[Fusion: motion + breathing]
    end
    Server --> Motion
    Server --> Breath
    Motion --> Fusion
    Breath --> Fusion
    Fusion -- occupancy per zone --> HA[Home Assistant]
```

Each node runs the *same* firmware image and decides its own role (TX
sender or RX receiver) from its own MAC address at boot — see
[firmware/mesh_node](firmware/mesh_node). TX nodes broadcast an ESP-NOW
beacon at up to 50 Hz; RX nodes compute CSI on every received beacon and
forward it over UDP to a server, which extracts amplitude/phase features per
link (see [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)).

Why *bistatic* (dedicated TX/RX pairs) rather than a full N-to-N mesh where
every node both sends and receives: the full-mesh approach is what motion
detection is built on and it works fine there, but it turned out to be the
wrong shape for breathing detection — see JOURNEY.md for why, and
[github.com/heyfinal/wifi-ghost](https://github.com/heyfinal/wifi-ghost) for
someone else independently landing on the same idea.

## Repo layout

```
firmware/mesh_node/   ESP-IDF project — the node firmware (role-based TX/RX)
server/               Python, runs on the collector (a Raspberry Pi in the
                       original deployment, anything on the LAN works)
  collect/              raw CSI recorders + baseline-calibration builders
  motion/               RTI motion solver
  breathing/             per-link breathing consensus + calibrated presence detector
  ha_integration/       Home Assistant / FritzBox ground-truth tooling
  diagnostics/          gain/AGC diagnostic
  config/               *.example.json — copy, then fill in your own home
tools/                 standalone browser tools (no server needed)
  bistatic_planner.html  drag-and-drop floor-plan tool for placing TX/RX pairs
ml/                    classifier: dataset builder, feature extraction,
                       training + evaluation pipeline (see ml/README.md)
docs/                  architecture, hardware notes, calibration guide,
                       results, and the full honest project journey
scripts/               flash_bistatic.sh — flash helper
```

## Quickstart

1. **Hardware**: ESP32-S3 boards (any dev kit works; see
   [docs/HARDWARE.md](docs/HARDWARE.md) for antenna orientation, PSU, and
   case guidance — these matter more than you'd think).
2. **Plan your layout**: open `tools/bistatic_planner.html` in a browser (no
   server needed), lay out your rooms and still-zones (beds, sofas), drag
   TX/RX pairs until each zone shows a short green path.
3. **Firmware**: `cp firmware/mesh_node/main/wifi_creds.h.example
   firmware/mesh_node/main/wifi_creds.h`, fill in your WiFi + server IP, set
   `TX_SUFFIX` in `main/app_main.c` to your TX nodes' MAC suffixes, build and
   flash every node with the same image (`scripts/flash_bistatic.sh` helps).
4. **Server**: `pip install -r server/requirements.txt`, copy
   `server/config/*.example.json` to their real names and fill in your
   layout (or export it straight from the planner tool).
5. **Calibrate**: with the home empty, record a baseline and build it into
   the fixed threshold files — see [docs/CALIBRATION.md](docs/CALIBRATION.md).
   Skipping this step is the single most common way to get a system that
   either never triggers or never shuts up.
6. **Run**: `server/motion/mesh_rti.py` for motion, `server/breathing/presence_detect.py`
   for calibrated still-zone presence.

## Prior art this project stands on

- [Espressif's `esp-csi`](https://github.com/espressif/esp-csi) — the base
  CSI extraction framework the firmware is built from.
- [WiFi-Ghost](https://github.com/heyfinal/wifi-ghost) — the bistatic,
  manually-labeled-zone idea that unstuck the breathing detector after the
  full-mesh tomography approach failed.
- Pulse-Fi (a dedicated-sender vitals PoC) and the NBVI subcarrier-selection
  idea from [ESPectre](https://github.com/francescopace/espectre) — both
  referenced in `docs/JOURNEY.md` for where they informed design choices.

## License

MIT — see [LICENSE](LICENSE). Home layouts, WiFi credentials, and API tokens
are never included; every `*.example.json` needs your own values.
