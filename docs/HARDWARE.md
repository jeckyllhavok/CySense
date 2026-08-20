# Hardware

## Nodes

Any ESP32-S3 dev board with CSI support works; the reference deployment
used a mix of ESP32-S3-DevKitC-1 boards and a couple of display-equipped
S3 boards (display unused, LED disabled to remove a light source in
bedrooms). Newer chips (S3/C6/C5) have measurably better RF frontends than
the original ESP32 — prefer them if buying new.

A typical home deployment needs somewhere around 6-10 nodes: a handful of
RX receivers (roughly one per room you want motion coverage in) plus 1-3
dedicated TX beacons placed per `tools/bistatic_planner.html`.

## Power supplies — the single biggest lever

**Audit power before anything else.** An underrated, worn, or
under-specified 5V supply injects ripple straight into CSI amplitude and
reads as constant "motion" in an empty room — this project measured a
**25x** drop in false empty-room signal just from swapping power supplies,
bigger than any placement or antenna fix found afterward (see
`docs/JOURNEY.md`, "The PSU lesson"). Concretely:

- Use **new**, adequately rated supplies — ≥1A is the floor, ≥2.5A per node
  gives comfortable headroom and was the standard settled on here.
- Match supplies across all nodes if you can. Consistent electrical
  conditions make the empty-house calibration (see CALIBRATION.md) apply
  more evenly across nodes.
- Old phone chargers with degraded smoothing capacitors were the specific
  repeat offender in this project — don't reuse a charger you can't vouch
  for.
- **A shared power strip is not automatically safe.** One confound in this
  project turned out to be a *second* device (an old charger for something
  else entirely) sharing an outlet with a node, whose variable charging
  load produced a jumpy, high false signal that looked deceptively like a
  moving person. Audit anything sharing power with a node, not just the
  node's own supply.
- Which of a board's two USB-C ports (UART bridge vs. native USB) you use
  for power makes no measurable difference to CSI quality — pick the UART
  port as the default since it's also the one you can debug/reflash over
  without extra config, and use the same port choice across all nodes for
  consistency.

## Antenna orientation

The PCB antenna's **polarization axis** (not which way the board "faces")
is what determines link coupling strength between two nodes:

- Keep every node's antenna on the **same axis** (e.g. all vertical). A
  node mounted "upside down" but still vertical couples identically to one
  mounted right-side-up — only the axis matters, not the direction along
  it.
- **Never mix vertical and horizontal.** Crossed polarization between a TX
  and an RX can cost 10-20dB of link strength — far more than any
  placement optimization can recover. If some nodes must be mounted
  differently for practical reasons (cable routing, a specific wall
  mount), it is the *axis* that must stay consistent, not the orientation.
- Point the antenna end of the board away from the wall / toward the room
  the link needs to reach, not into the wall behind it.

## Wall mounting and case standoff

- **1-2cm standoff from the wall, not flush.** A PCB antenna's reactive
  near-field extends roughly 2cm; anything inside that zone (including the
  wall itself) detunes the antenna and reduces its efficiency. A flush
  mount against different wall materials (masonry vs. drywall) also
  produces inconsistent detuning node-to-node, which works against the
  baseline calibration holding evenly across the mesh.
- A cheap way to get the standoff for free: some enclosures leave open
  space below the board for GPIO pin headers you're not using — mounting
  the board with that empty space facing the wall gives you the standoff
  with zero extra part.
- Case material: PLA/PETG are RF-transparent and fine. Avoid metal
  fasteners, metallic-pigment filament, or mounting directly to/near a
  metal surface (a metal cabinet, a metal-backed shelf) close to the
  antenna — that matters far more than wall material choice or mount
  orientation.
- **Re-run the empty-house baseline calibration (CALIBRATION.md) after any
  physical change** — new cases, a repositioned node, rearranged
  furniture. The calibration is a snapshot of the RF environment, not a
  property of the code.

## Diagnosing a bad node/link quickly

- `server/diagnostics/diag_gain.py` compares gain-hunting behavior
  (AGC switching) and raw amplitude coefficient-of-variation across links
  — useful for spotting a link with pathological AGC behavior before it
  pollutes a baseline recording.
- `server/collect/mesh_linkmon.py` is a live per-link packet-rate and
  amplitude-variance monitor — the fastest way to see, in real time, that a
  node just repositioned is (or isn't) landing on the shared WiFi channel
  and producing the packet rate you expect. If a node is only receiving
  half the expected rate, or shows up on the wrong channel after a reboot,
  see `docs/JOURNEY.md` ("The channel bug") before assuming it's a range
  problem.
