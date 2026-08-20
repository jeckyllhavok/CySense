# Calibration

Every detector in this project is calibrated against a **real empty-house
recording**, not hand-picked constants. Treat calibration as a snapshot of
your specific RF environment at a point in time — re-run it after moving a
node, changing a case, rearranging furniture, or swapping a power supply
(see `docs/HARDWARE.md`). Skipping calibration, or reusing someone else's
numbers from a different home, is the most common way to end up with a
detector that either never triggers or never stops triggering.

## 1. Motion baseline

**Empty the house** (or at least the rooms you're calibrating), then:

```bash
python3 server/collect/mesh_record2.py 1500        # ~25 min, writes still_record.jsonl
python3 server/collect/build_motion_baseline.py still_record.jsonl -o server/config/mesh_baseline.json
```

This computes the 60th-percentile common-mode-removed amplitude variance
per link and freezes it as a **fixed** reference. `server/motion/mesh_rti.py`
subtracts this baseline (absolute difference, not a ratio — see
`docs/JOURNEY.md` for why ratio-normalization was tried first and rejected)
before treating anything as motion.

Sanity-check: with the recording still fresh, watch `mesh_rti.py` live
against the empty house for a couple of minutes — it should report "quiet"
essentially the whole time. If it doesn't, the baseline didn't capture a
genuinely undisturbed environment (a person walked through, a device
turned on partway through) — re-record.

## 2. Breathing spectral baseline

Also with the house empty:

```bash
python3 server/collect/mesh_spec_record.py 1500     # ~25 min, writes breath_spec.jsonl
python3 server/collect/build_breath_baseline.py breath_spec.jsonl -o server/config/mesh_breath_baseline.json
```

This records the median empty-room power spectrum (30 bins across the
0.15-0.55Hz breathing band) **per link**, not just a single number — an
empty link's floor is not flat across frequency (stationary devices, AGC
residue, and geometry all shape it unevenly). `server/breathing/*.py`
subtracts this per-bin floor before looking for a peak, so what remains has
to be a real excess over genuine silence.

## 3. Presence-detector thresholds (the more important one)

This is the calibration step that actually determines whether the presence
detector (`server/breathing/presence_detect.py`) is usable at all — see
`docs/JOURNEY.md`, "The reframe that matters most," for why the obvious
metric (how often does a peak appear) doesn't work and had to be replaced.

With the house empty, record per-link breathing consensus over time:

```bash
python3 server/breathing/presence_record.py 900     # ~15 min, writes presence_base.jsonl
```

Then sweep candidate parameters against that recording and pick the
combination with the lowest — ideally 0% — false-positive rate across all
of your still-zone links:

```python
import json, numpy as np, collections
rows = [json.loads(l) for l in open("presence_base.jsonl")]
by_link = collections.defaultdict(list)
for r in rows:
    by_link[r["link"]].append((r["bpm"], r["conf"]))

def false_positive_rate(link, window, conf_min, min_strong, std_max, persistence_max):
    seq = by_link[link]; hits = total = 0
    for i in range(window, len(seq)):
        strong = [b for b, c in seq[i-window:i] if c >= conf_min]
        if len(strong) < min_strong:
            continue
        total += 1
        half = len(strong) // 2
        m1, m2 = np.median(strong[:half]), np.median(strong[half:])
        if np.std(strong) < std_max and abs(m1 - m2) < persistence_max:
            hits += 1
    return 100 * hits / max(total, 1)
```

The reference deployment's sweep (30-50 cycle windows, conf≥40, std<2.5-3.0,
persistence<3.0/min) landed on **window=40 cycles (~3.3min), std<3.0/min,
persistence<3.0/min → 0% false positives** across six still-zone links on a
13-minute recording; a shorter window (30) or looser std threshold (3.5)
let 6-18% of empty windows through. **Do not reuse these exact numbers
blind** — re-run the sweep against your own empty-house recording; link
geometry, node count, and RF environment all shift where the sweet spot
is. What generalizes is the *method* (rate-concentration, not peak
frequency) and the sweep procedure, not the specific numbers.

Update `W`, `CONF`, `MINSTRONG`, `STDMAX`, `PERS` at the top of
`server/breathing/presence_detect.py` with whatever your own sweep finds,
then sanity-check live the same way as step 1: with the house still empty,
every configured zone should report "empty" continuously for several
minutes before you trust it against real occupancy.

## When to re-calibrate

- Any node physically moved, re-cased, or re-powered with a different PSU.
- Furniture rearranged in or near a still-zone.
- Seasonal: WiFi environments drift (neighbors' routers, new devices) —
  a periodic re-check is cheap insurance.
- Before trusting a **new** still-zone link you haven't calibrated before —
  the presence-detector thresholds are per-link-set, not universal.
