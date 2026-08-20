# The Journey

This is the honest, chronological account of how this system got built —
including the approaches that failed, because in CSI sensing the negative
results turn out to be worth more than the positive ones. Most public CSI
projects only publish the demo that worked; this one keeps the dead ends
too, with the numbers that killed them.

## Origin: "can we triangulate with ESPs?"

The idea started as "mesh some ESP32s and triangulate." That's not actually
possible with single-antenna ESP32s (no angle-of-arrival, and 20/40MHz
bandwidth gives ~15m range resolution — useless indoors). The feasible
version of the idea is **multistatic link-disturbance localization**, aka
RF tomography (RTI, Patwari & Wilson): mesh enough nodes that many
node-to-node links crisscross the home, and a person shows up as the
overlap of whichever links their body is currently disturbing.

## Proof of concept: it works, spectacularly

Two ESP32-S3 boards, one running `esp-csi`'s `csi_send`, one running
`csi_recv`, on a bench, antennas vertical, ~3-4m apart. Baseline amp_var
7-38 with nobody between them. Walking through the line: **100-2018**
(peaks up to 2018) — a 50-100x spike. This was the single cleanest signal
of the whole project and the reason to keep going: a direct node-to-node
link is a far more sensitive tripwire than a node-to-router link, because a
person crossing directly between two nearby antennas dominates far more of
the received power than they do crossing a link to a router meters away.

## Building the mesh: 7 nodes, then 8

Flashed 7 production nodes (one per room) with mesh firmware: every node
broadcasts ESP-NOW @20Hz *and* listens to every other node's broadcasts,
forwarding per-link CSI to a collector over UDP. Immediately ran into two
real problems:

- **Per-link scale incomparability.** Raw amp_var ranged from ~40 on a weak
  link to over 14000 on a strong one — summing them directly (what a naive
  RTI corridor-sum does) means the strong/short links completely dominate
  the image regardless of what's actually disturbed. Fixed with **per-link
  normalization**: a rolling 90s baseline, ratio = current / 30th-percentile
  of that window.
- **The two clusters that wouldn't bridge.** Some nodes only ever heard a
  subset of the others. An 8th spare node was added and TX power was
  cranked to hardware max trying to physically bridge what looked like an
  RF-range problem. It helped a little, inconsistently. **This diagnosis
  was wrong**, and staying wrong for days is the first real lesson here —
  see below.

## The PSU lesson

Before the channel bug (next section), a separate and even more mundane
confound dominated the early data: two nodes read a stationary "occupied"
signal (amp_var ~50) in rooms that were provably empty. Four increasingly
exotic hypotheses were tested and refuted one at a time — a bathroom fan, a
kitchen through-wall RF-leak, a nearby gaming PC, a person actually being
there — before the real cause turned up: **worn-out phone-charger power
supplies**. Swapping every node to a fresh, adequately-rated (≥1A, later
standardized on ≥2.5A) power supply dropped the false "occupied" reading by
up to **25x**, and fixed it on every affected node without exception.

**Lesson, generalizable to any CSI project**: audit power before you audit
anything else. A cheap, ripple-y power supply's noise rides straight into
the CSI amplitude and looks exactly like environmental signal. It is a
bigger and more common confound than walls, appliances, or geometry.

## The channel bug: the "two clusters" were never about distance

Weeks into the mesh work, a routine node reposition produced a strange
result: moving one node a few meters changed *which* other nodes it could
hear, inconsistently, even across reboots with the node in the exact same
spot. The reflex explanation ("RF range, walls") had already failed to
predict this. A direct experiment — reboot the same node repeatedly, log
which WiFi channel and which access point it associates to each time —
found the actual cause in under five minutes: **the two home APs (routers)
were on two different WiFi channels**, and ESP-NOW only works within one
channel. A node's strongest-AP-selection logic would non-deterministically
land it on either AP at boot, silently splitting the mesh into two mutually
deaf halves depending on which channel it happened to land on.

Every earlier explanation for the "two islands" — RF range, walls, needing
a bridge node, needing more TX power — was retroactively wrong. Locking
both APs to the same fixed WiFi channel (and disabling auto-channel, which
would otherwise drift them apart again) turned the mesh into a genuine
complete graph overnight: every node started hearing every other node.

**Lesson**: before trusting a geometry/RF explanation for connectivity
gaps, check the boring network-layer facts first (channel, band, AP
association) — they're cheap to check and were the actual answer twice in
this project (see the PSU lesson above for the other time "it must be
physics" was wrong).

## Motion localization: works, with real caveats

With a genuine full mesh, a proper RTI solver was built: per-link
normalized disturbance paints a Gaussian corridor between each disturbed
link's two endpoints, corridors accumulate into an image, and multi-target
detection takes the top-K local maxima with non-max suppression and a
minimum-link-support requirement (a lone noisy link can no longer fake a
person). A walking test tracked a person cleanly room-to-room. Two
persistent weaknesses that took real iteration to nail down:

- **Central bias**: voxels near many crossing links (a hallway, a central
  node) accumulate disturbance from *any* motion anywhere and read as
  falsely occupied, unless the image is normalized by voxel *coverage*
  (how many links pass near that point at all), not just raw accumulated
  disturbance.
- **Ratio vs. absolute disturbance**: normalizing by ratio-to-baseline
  overweights any link with a very low, quiet baseline (a single flaky
  weak link swings from "quiet" to "10x quiet" for tiny absolute changes)
  — switching to **absolute** disturbance (current − baseline, not
  current ÷ baseline) made the detected hotspot actually follow a walking
  person's route instead of collapsing to whichever link happened to be
  quietest.

## Common-mode removal: the fix that also unlocked breathing

A recurring, frustrating artifact: some links (typically short, strong,
line-of-sight ones) showed enormous raw amplitude variance — up to
**4500+** on a link with *nobody in the house* — while physically similar
but weaker links stayed near-flat. Diagnosis: the receiver's automatic gain
control (AGC) on a strong link sits right at a gain-switching threshold and
hunts between gain steps continuously; each switch scales every subcarrier
together and shows up as huge apparent "motion" that has nothing to do with
anyone moving. **Common-mode removal** — divide every CSI frame by its own
mean amplitude across subcarriers before computing anything else — cancels
this shared per-frame gain factor and turned the worst-offending link's
empty-house floor from **4575 to 79**. This single fix:

- rescued several links that had been unusable due to gain-hunting,
- became the basis of the breathing-detection pipeline (below), which
  needs the AGC noise gone *before* looking for a sub-Hz chest-modulation
  signal, since AGC artifacts and breathing occupy overlapping timescales.

## Breathing: the first real win — and its real limits

With common-mode removal plus a 1/f-whitened, cross-subcarrier-consensus
FFT approach (see ARCHITECTURE.md), the first genuinely still-person
detection worked: a child lying still in one room showed **100% consensus,
±0.3 breaths/min** stability on the strongest link. The next validation was
against a real ground truth: the project's own author sat still in an
office, was measured live, and hand-counted their own breaths for 60
seconds — **17 counted vs. ~19/min measured**, within a couple breaths/min
and the discrepancy explained by body motion in the second half of the
count window.

This felt like it should generalize to whole-home multi-person
localization by aggregating across many links. It did not, and figuring
out why — and how thoroughly — is the most important negative result in
this project.

## The tomography detour, and the 27-minute test that ended it

Two increasingly sophisticated approaches were tried to localize *which*
room a breathing person was in, using the full mesh's ~28 links:

1. **Per-frequency RTI** (spatial inversion, analogous to the motion
   solver but per breathing-frequency bin): failed to find real sleepers
   even with good link coverage, while confidently hallucinating "breathers"
   at well-connected central nodes.
2. **Link-cluster voting** (Hough-style: every stable-consensus link votes
   for both its endpoint nodes at its detected rate; a node wins if enough
   votes converge): a real improvement — it caught sleeping occupants a
   tomography approach had completely missed — but still leaked false
   positives at well-connected nodes, needing a local-maximum gate and a
   rate-tightness gate to partially suppress it.

Both looked promising in short, favorable snapshots. The decisive test was
a **27-minute continuous run with a controlled, known-stable occupancy**
(two people asleep in one room, one child lying still in another, everyone
else genuinely away). Result: **occupied zones were detected no more often
than empty ones** (8%/4% of cycles for the two truly-occupied zones vs.
7-10% for zones that were empty the entire time), and even after
restricting to a plausible resting-breath-rate band, empty zones triggered
**roughly twice as often** as occupied ones. The longest unbroken correct
detection of the sleeping room across the whole 27 minutes was **5
seconds**.

**Conclusion, stated plainly: whole-home, multi-person breathing
localization via a general-purpose CSI mesh does not work reliably with
these techniques.** The earlier positive snapshots were real but were
favorable moments (one person, deliberately still, on a naturally good
link, at the right instant) rather than a robust steady state. This matches
the broader CSI-sensing literature, where multi-person respiration in
arbitrary rooms remains an open problem — it is not a tuning oversight in
this project specifically.

## A wrong hypothesis, killed in thirty seconds by the right tool

Before abandoning tomography, the recurring central-node "phantom
breather" artifacts (~14/min at one location, ~26/min at another,
persistent even in an empty house) looked exactly like a stationary 2.4GHz
device modulating the link. The prime suspects were smart speakers, one per
room. A `fritzconnection`-based script queried both home routers over
TR-064 for the actual WiFi band every suspect device was really on:
**every single smart speaker turned out to be on 5GHz** — invisible to a
2.4GHz ESP-NOW mesh by construction. The only real 2.4GHz emitters in the
house turned out to be a game console and a smart fridge, neither near the
false-positive locations. The phantom breathers were confirmed to be
algorithmic artifacts (central-bias, as above), not devices — a conclusion
reached in one query instead of days of guessing, once the right
diagnostic (ask the router, don't infer from vibes) was used. See
`server/ha_integration/fritz_wlan.py` / `fritz_sync.py`.

## The pivot: give up on inference, do bistatic tripwires instead

Researching how other projects handle this (`esp-csi`'s own presence
examples, a dedicated-sender vitals PoC ("Pulse-Fi"), and
[WiFi-Ghost](https://github.com/heyfinal/wifi-ghost)) turned up the pattern
this project had been missing: **every project that reliably detects a
still/sleeping person uses one dedicated, well-aimed TX-RX link, not
inference across a general mesh.** WiFi-Ghost states this explicitly: it
does "occupancy at the bistatic-path level, not room-level granularity" —
the room label is **assigned by where you physically put the nodes**, not
computed. This directly explains why link-cluster/tomography failed: they
were trying to solve an inference problem that the working alternative
sidesteps entirely by construction.

This also reframed what "the mesh" is even for: full N-to-N connectivity
is still exactly right for *motion* (many crossing links, unknown-in-advance
path), but wrong for *breathing/stillness* (one specific, chosen link per
zone). The system now runs both shapes at once — see ARCHITECTURE.md.

Consequences of the pivot:

- **Firmware rewrite**: role-based TX/RX per node (by MAC), one image
  flashed everywhere, TX beacon rate raised 20→50Hz (dedicated senders can
  afford the extra channel time; a full N-to-N mesh at 50Hz would have
  collided constantly). Verified live: all 8 nodes came up as exactly 12
  clean bistatic links (6 RX × 2 TX), each at ~50 packets/s, with zero of
  the old chaotic full-mesh links left over.
- **A drag-and-drop floor-plan planner** (`tools/bistatic_planner.html`)
  that scores candidate TX/RX placements by *path length* (short = good)
  and flags paths that pass through a real solid wall (measured as an
  actual >0.8m pass-through, not just "the line touches the room's
  bounding box," which falsely penalized paths that only grazed a corner)
  — because the first version of this idea, tried with two centrally-placed
  TX nodes, reproduced the exact same central-bias problem as the mesh: a
  motion test with the whole house awake and moving showed *every* link
  lighting up, including a stationary-device-polluted kitchen link peaking
  at **1857** with nobody there, because a long line from a central sender
  crosses half the house. Short, deliberately-aimed pairs fix this by
  construction; long central broadcasts don't, no matter how the
  receiving end is analyzed.

## Confirming the pivot actually helps

Repeating the breathing test after moving both TX nodes to genuinely better
(shorter, more direct) positions produced the first breathing-detection
results with real, live-triggering stability flags rather than the
detector's stability check merely reporting "unstable, but the median
happens to look sane anyway": one link locked to **STABLE ~19/min (±1.3)**
for a sleeping occupant, and a second, independently-aimed link on the same
bed showed a persistently *different* concentrated rate (~17/min) —
plausibly the two sleepers being separated by link geometry rather than
signal processing, something the earlier whole-mesh approaches never
managed. The improvement traced directly to physical repositioning, not to
any change in the detection code — which is itself a useful confirmation
that the earlier failures were a placement problem, not a fundamentally
unworkable idea.

## The reframe that matters most: presence, not the exact rate

A late but important correction of scope: the original 27-minute failure
was measured against a strict standard — *stable, accurate breathing rate*
— that turned out to be stricter than the actual goal. The real goal is
binary: **is a still person here, yes or no.** The exact rate is a nice-to-
have, not the deliverable.

This reframing changed how "presence" should be measured, and the obvious
first instinct — "count how often a breathing-band peak appears" — was
tested against a real 15-minute empty-house recording and turned out to be
**wrong**: an empty link throws a peak in the band 64-82% of the time (an
empty bed's link showed a peak with strong consensus 40% of the time). Peak
*frequency* does not discriminate occupied from empty at all.

What does discriminate, found by the same empty-house calibration: **rate
concentration over time**. Empty links scatter their detected rate across
the whole band (std ≈ 5-6/min, i.e. a different "guess" every cycle);
occupied links converge on essentially one value (the same earlier tests
had already shown std ≈ 1.3-2.4/min for real sleepers). A parameter sweep
against the real empty recording (window length, consensus threshold, rate-
std threshold, a persistence check comparing the first vs. second half of
the window) found a configuration with **0% false positives across all six
tested still-zone links** on that data, then confirmed live: with a person
sitting in an unmonitored room, all three monitored zones correctly
reported empty. This is `server/breathing/presence_detect.py`, and its
exact thresholds are not defaults — they came from that calibration run
and should be re-derived for any different home (see CALIBRATION.md).

## What's still open

- A live office/desk test (sitting, working, near a PC) stayed
  "not detected" across a full test — the hardest case so far, likely a
  mix of a nearby PC's own stationary RF signature, the fact that "sitting
  and typing" is not as still as "lying in bed," and a genuinely bad WiFi
  night confounding the link. Needs a clean re-test.
- A proper fusion layer (motion, which reacts in ~1s, handed off to
  breathing, which needs ~90s-3min to lock) feeding a single per-zone
  occupancy state into Home Assistant is designed but not yet built — see
  ARCHITECTURE.md.
- Two planned validation sessions with real single-occupant ground truth
  (via PIR trail + manual declaration, and separately via PIR + a child's
  phone as a passive tracker) to (a) find and fix the motion layer's
  remaining central-bias false positives with real data instead of
  guesswork, and (b) directly compare detection reliability for an adult
  vs. a child — smaller body mass means weaker RF disturbance and a faster
  natural breathing rate, both of which are open questions for how well
  this generalizes beyond one body type.
- The ML classifier (`ml/`) is designed and ready to train the moment that
  ground-truth data exists, but does not yet have real labeled data behind
  it — see `ml/README.md` for exactly what's built vs. what's pending.
