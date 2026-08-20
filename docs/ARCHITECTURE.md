# Architecture

## Layers

```
┌─────────────────────────────────────────────────────────────────┐
│ Home Assistant (occupancy binary_sensor per zone)                │
└───────────────────────────────▲───────────────────────────────────┘
                                 │ MQTT / REST
┌────────────────────────────────┴──────────────────────────────────┐
│ Fusion (planned): state machine combining motion + breathing       │
│   BELEGT if (motion now) OR (breathing now) OR (motion < Xmin ago) │
└───────────▲───────────────────────────────────────▲────────────────┘
            │                                        │
┌───────────┴────────────┐          ┌────────────────┴───────────────┐
│ Motion (RTI)             │          │ Breathing (per-link consensus) │
│ server/motion/mesh_rti.py│          │ server/breathing/*.py          │
│ fast (~1s), amp_var vs.  │          │ slow (~90s FFT window), rate-  │
│ fixed empty-house floor  │          │ concentration vs. empty floor  │
└───────────▲───────────────┘          └────────────────▲───────────────┘
            │           per-link CSI over UDP :5006      │
┌───────────┴──────────────────────────────────────────┴───────────┐
│ Server: binds UDP, demuxes packets by (rx_mac, tx_mac) into        │
│ per-link ring buffers, feeds both consumers                        │
└───────────▲──────────────────────────────────────────────────────┘
            │ UDP, MESH packet format (see below)
┌───────────┴──────────────────────────────────────────────────────┐
│ ESP32-S3 mesh nodes — one firmware image, role decided by MAC      │
│  RX nodes: receive TX beacons, compute gain-compensated CSI,      │
│            forward over UDP. Do not transmit.                     │
│  TX nodes: broadcast an ESP-NOW beacon at SEND_FREQ_HZ, max power. │
│            Do not compute or upload CSI.                          │
└─────────────────────────────────────────────────────────────────┘
```

## Why bistatic (dedicated TX/RX pairs), not full mesh

The system actually runs **two different topologies for two different
jobs**, and conflating them is the mistake this project made first (see
[JOURNEY.md](JOURNEY.md)):

- **Motion** wants *many* crossing links, because a moving person disturbs
  whichever links happen to cross their path, and you don't know in advance
  where that will be. A full N-to-N mesh (every node broadcasts, every node
  listens) maximizes the number of link crossings and is the right shape
  here — this is what `server/motion/mesh_rti.py` consumes.
- **Breathing/stillness** wants the opposite: *one* link, chosen on purpose,
  that crosses exactly the spot where a person will be still (a bed, a
  sofa). A full mesh gives you 20+ links per zone, most of which don't cross
  anyone and just add noise (or worse, a central/well-connected node picks
  up faint "spillover" from breathing happening elsewhere in the house and
  reports a phantom occupant). Bistatic tripwires with a manually-placed
  TX/RX pair per zone (see `tools/bistatic_planner.html`) sidestep this
  entirely: there's no "which room" inference to get wrong, because the
  wiring already tells you which room a triggered link means.

The current firmware runs the mesh in a **hybrid** shape to get both: a
small number of dedicated TX beacons (2 in the reference deployment) at a
higher rate (50 Hz, vs. 20 Hz for the earlier all-broadcast mesh) for
cleaner per-link SNR, with every other node purely receiving. Motion
detection uses whichever of those links happen to be useful; breathing
detection uses the specific TX-RX pairs the planner tool says cross a
still-zone.

## Packet format (node → server, UDP, little-endian)

```
magic[4]   = "MESH"
node_id    u8
my_mac     u8[6]     the node emitting this packet (the RX)
peer_mac   u8[6]     the node whose beacon this CSI was measured on (the TX)
rssi       i8
channel    u8
gain_x256  u16        AGC gain compensation factor, fixed-point *256
csi_len    u16
csi_data   i8[csi_len] raw OFDM subcarrier I/Q samples
```

A **link** is keyed by `(my_mac, peer_mac)` — i.e. the packet already tells
you which directed TX→RX pair it belongs to; the server never has to guess.
The server multiplies each I/Q sample pair's magnitude by `gain/256` before
any further processing — CSI amplitude without this compensation is
dominated by the receiver's own automatic-gain-control state, not by
anything in the environment (see JOURNEY.md, "AGC gain-hunting").

## Feature pipeline (per link, per analysis window)

1. **Gain compensation** — see above, done once at ingest.
2. **Subcarrier selection** — keep only subcarriers with mean amplitude
   above a noise floor (`> 3`); a proper NBVI-style stability-ranked
   selection is a documented but not-yet-implemented improvement (see
   `ml/README.md` — this is also where the ML classifier's feature
   engineering hooks in).
3. **Common-mode removal** — divide every frame by its own mean amplitude
   across the selected subcarriers. This is the single highest-leverage
   step in the whole pipeline: it removes residual AGC ripple that survives
   step 1, and is what turned unusable links (Camp confounds up to 50x
   baseline) into usable ones. See JOURNEY.md.
4. Two branches from here:
   - **Motion**: variance of the common-mode-removed amplitude over a ~1s
     window, compared against a *fixed* empty-house baseline per link (see
     `server/collect/build_motion_baseline.py`) — not a rolling baseline,
     which drifts upward during sustained motion and desensitizes itself.
   - **Breathing**: resample to 10 Hz, detrend, FFT per subcarrier, 1/f-
     whiten (divide by a smoothed version of its own spectrum), take each
     subcarrier's strongest peak in the 0.15–0.55 Hz band (9–33 breaths/min)
     as a "vote", then histogram the votes across all kept subcarriers.
     Many subcarriers agreeing on one frequency = a real periodic chest
     modulation; scattered votes = noise. See
     `server/breathing/resp_detect.py`.

## Presence decision (breathing branch)

The naive approach — "does this link show *a* breathing-band peak right
now" — does not work: an *empty* link throws a peak in the band 60–80% of
the time (device noise, multipath, AGC residue), so peak presence alone is
close to a coin flip. What separates occupied from empty, measured against
a real empty-house baseline, is **how concentrated the detected rate is
over time**:

- empty: peaks scattered across the whole band → rate std ≈ 5/min
- occupied (person breathing): rate concentrates around one value → std ≈ 1–2/min

`server/breathing/presence_detect.py` implements exactly this: over a
rolling window of `W` analysis cycles, require enough strong-consensus
detections *and* a rate standard deviation below a calibrated threshold
*and* a persistence check (first half of the window agrees with the second
half). The threshold values are not guessed — they came from a parameter
sweep against a real 15-minute empty-house recording (see
[CALIBRATION.md](CALIBRATION.md)).

## Ground-truth logging (for validating and, eventually, training)

`server/ha_integration/csi_ha_logger.py` is the basis for a continuous
ground-truth logger: it joins the CSI-derived signal with Home Assistant PIR
states and device-tracker (phone) presence. The intended validation
methodology, used throughout this project, is **single-occupant sessions**:
when exactly one person is home, their location is unambiguous at every
instant (PIR trail while moving, a manual "I'm in room X now" declaration
while still), so *any* CSI-reported occupancy elsewhere is by definition a
false positive. This is what the [ml/](../ml/) dataset builder expects as
input — see `ml/README.md`.
