# Results

Every number here was measured against a real occupancy ground truth (hand
counting, manual declaration, or a controlled empty/occupied state), not
eyeballed from a live demo. See `docs/JOURNEY.md` for the full narrative
behind each of these.

## Motion detection

- **2-node proof of concept**: baseline amp_var 7-38 with no one present →
  100-2018 (50-100x) while walking through a direct node-to-node line of
  sight.
- **Full-mesh RTI walk-test**: multi-target solver tracked a person cleanly
  room-to-room through a real apartment, with ghost suppression from a
  minimum-link-support requirement.
- **Empty-house false-positive check** (after absolute-disturbance +
  fixed-baseline fixes): near-zero false detections over a multi-minute
  live run in a genuinely empty house.
- **Known limitation**: a single centrally-placed transmitter reproduces a
  "central bias" — one link tested at 1857 (arbitrary units, ~50-100x a
  quiet link) in an empty kitchen simply because the line from a central
  TX to a distant RX passes near where motion was actually happening
  elsewhere in the house. Motion detection generalizes well across a full
  mesh; it does *not* automatically generalize to a small number of
  centrally-placed bistatic senders without the same absolute-baseline
  treatment applied per link.

## Breathing / stillness detection — single dedicated link

- **First validated case**: a child lying still, one link, **100% consensus,
  ±0.3 breaths/min** stability.
- **Self-counted validation**: the project author counted their own breaths
  for 60 seconds while being live-measured: **17 counted vs. ~19/min
  measured** on two independent links — within a couple breaths/min, the
  gap explained by body motion in the back half of the counting window.
- **After the bistatic pivot + repositioning the TX nodes**: one link
  locked to **STABLE ~19/min (±1.3)** for a sleeping occupant with a live-
  triggering stability flag (not just a stable-looking median); a second,
  differently-aimed link on the same bed independently converged on a
  **different** rate (~17/min) — a plausible (not yet confirmed as robust)
  case of two co-located sleepers being separated by link geometry alone.

## Whole-home breathing localization — does not work

- **27-minute continuous test**, known ground truth (2 people asleep in one
  room, 1 child lying still in another, everyone else genuinely away):

  | Zone | Ground truth | % of cycles detected |
  |---|---|---|
  | Sleeping-room bed | occupied (2 people) | **4%** |
  | Child's bed | occupied (1 person) | **8%** |
  | Living-room sofa | empty | 10% |
  | Office desk | empty | 9% |
  | Hallway | empty | 7% |
  | Kitchen | empty | 2% |

  Occupied zones were **not** detected more often than empty ones. With
  detections additionally filtered to a plausible resting-breath-rate band
  (11-17/min), occupied zones logged 22 hits total vs. **41 hits across the
  empty zones** — worse, not better. The longest unbroken correct detection
  of the truly-occupied sleeping room across the full 27 minutes was **5
  seconds**.
- Two increasingly sophisticated localization algorithms (per-frequency
  spatial inversion, then link-cluster voting) were tried before this test;
  both looked promising in short snapshots and both failed this long-run
  check. See `docs/JOURNEY.md` for the algorithmic detail.

## Empty-house calibration for the presence detector

15-minute empty-house recording, six still-zone links (two per bed/sofa
zone):

| metric | finding |
|---|---|
| how often an *empty* link shows a breathing-band peak (consensus ≥ 40%) | **64-82%** of windows — peak presence alone does not discriminate occupied from empty at all |
| detected-rate spread on an empty link | std ≈ **5-6 breaths/min** (scattered) |
| detected-rate spread on a real occupied link (from earlier tests) | std ≈ **1.3-2.4 breaths/min** (concentrated) |
| parameter sweep result | window=40 cycles, std<3.0/min, persistence<3.0/min → **0% false positives** across all six links on this recording |
| live sanity check | with a real person sitting in an *unmonitored* room, all three monitored still-zones correctly reported empty continuously |

See `docs/CALIBRATION.md` for the exact procedure and why these specific
numbers are a starting point to re-derive per home, not universal
constants.

## Diagnosed and ruled-out confounds

- **Power supplies**: swapping degraded phone chargers for new, adequately-
  rated units dropped a false "occupied" reading in an empty room by up to
  **25x** — the single biggest lever found in this project, ahead of any
  RF/placement fix.
- **WiFi channel mismatch**: two access points on different channels
  silently split the mesh into two mutually-deaf clusters; every earlier
  "it must be RF range" explanation for this was wrong. Fixed by pinning
  both to the same channel.
- **AGC gain-hunting**: a short, strong link's automatic gain control can
  hunt between gain steps continuously, producing empty-house amplitude
  variance up to **4575** on a link with nobody home. Common-mode removal
  (dividing each frame by its own cross-subcarrier mean) brought that same
  link's empty floor down to **79**.
- **Smart-speaker false suspicion**: persistent "phantom breather" readings
  at two fixed locations were suspected to be smart speakers (one per
  room). A TR-064 query of the actual WiFi band in use found **every**
  smart speaker on 5GHz — physically incapable of interfering with a
  2.4GHz ESP-NOW mesh. The real cause was confirmed to be an algorithmic
  central-bias artifact, not a device.
