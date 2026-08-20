# ML classifier

## Status: pipeline is complete, no trained model ships in this repo

Everything below — dataset builder, feature extraction, training, evaluation
— runs end to end today against **synthetic** data (`python3 synth_data.py`
generates a plausible fake dataset). It has **not** been trained on real
labeled data yet, because that data doesn't exist yet: it depends on the
single-occupant ground-truth sessions described in `docs/JOURNEY.md`
("What's still open"). Do not trust a model file that shows up here without
also finding the session log it was trained and validated against — see
"Evaluation methodology" below for why that discipline specifically matters
in this project.

## What problem this actually solves

The rule-based detectors (`server/motion/mesh_rti.py`,
`server/breathing/presence_detect.py`) already work — they're the ground
truth this classifier is trained *against*, not a replacement being trained
blind. What they don't do is **combine** their signals into one per-zone
occupancy decision: that fusion is currently a hand-designed state machine
(motion is fast but only fires on movement; breathing is slow but covers
stillness; combine with a timeout — see `docs/ARCHITECTURE.md`). A
classifier trained on real labeled sessions can learn that combination
(and its thresholds) from data instead of by hand, and — the main reason
to bother — can learn it **per zone**, since the JOURNEY.md results show
detection reliability already varies a lot link to link and zone to zone
in ways a single global rule can't capture.

This is deliberately *not* an attempt to learn presence straight from raw
CSI with a deep model. Two reasons:

1. **Data volume.** This project's real labeled data will be measured in
   hours, not the tens-of-thousands-of-hours scale that makes raw-CSI deep
   learning (1D-CNN/LSTM on subcarrier time series) actually generalize.
   Small labeled datasets overfit deep models fast and silently — this
   project already has one cautionary tale on file: a pretrained CSI
   embedding model, evaluated honestly against real captures, performed
   *worse* than raw hand-engineered features and scored near chance on its
   own headline benchmark (see the RuView evaluation referenced in project
   history). Hand-engineered features plus a shallow model is the
   appropriately-sized tool for the data this project will actually have.
2. **Interpretability matters here more than usual.** This entire project's
   progress came from being able to say *why* a detector was wrong (AGC
   gain-hunting, a WiFi channel split, a bad power supply, a central-bias
   RTI artifact) and fix the actual cause. A tree ensemble's feature
   importances and per-prediction explanations keep that debuggability; a
   deep net trained on raw CSI would throw it away for a use case that
   doesn't need it yet.

## Model choice: `HistGradientBoostingClassifier` (scikit-learn)

Gradient-boosted trees on the engineered feature set (see `features.py`).
Chosen specifically because:

- No extra native dependency beyond scikit-learn — installs cleanly on a
  Raspberry Pi (aarch64), where `lightgbm`/`xgboost` wheels are less
  reliably available.
- Handles missing values natively (a link legitimately has no breathing
  reading in a short window — this happens constantly and shouldn't need
  imputation hacks).
- Built-in class-weight balancing for the (typical) long stretches of
  "empty" vs. short "occupied" windows.
- Trains in seconds to low minutes on this scale of data, on a CPU.
- Feature importances and (via `permutation_importance`) per-feature
  contribution are directly available for the confound-hunting habit this
  project relies on.

`model.py` is written as a small factory so swapping in `lightgbm` (if you
have real, larger datasets later, e.g. months of continuous multi-home
data) or a plain `LogisticRegression` sanity baseline is a one-line change,
not a rewrite.

## Pipeline

```
server/ha_integration/ground_truth_logger.py   (raw per-cycle CSI signals + PIR + declaration)
                    │
                    ▼
ml/dataset/build_dataset.py    (joins signals + ground truth -> labeled feature table)
                    │
                    ▼
ml/train.py         (leave-one-session-out CV, trains final model, saves it)
                    │
                    ▼
ml/evaluate.py       (metrics on a held-out session, time-of-day stratified check)
```

### 1. Collect ground truth

Run `server/ha_integration/ground_truth_logger.py` during a **single-
occupant** session (see `docs/JOURNEY.md` for why this is the ground-truth
methodology used throughout this project): exactly one tracked person home,
their location unambiguous at every instant via PIR trail (moving) or a
manual `declared_room.txt` (still). Label the session with `--session-label`
(e.g. `adult_2026w1`, `child_2026w1`) — the schema is designed for at least
two independent sessions so `train.py` can do leave-one-session-out
validation rather than a random split, which would leak information across
time (see below).

### 2. Build the dataset

```bash
python3 ml/dataset/build_dataset.py \
    server/ha_integration/ground_truth_*.jsonl \
    server/config/zone_links.json \
    -o ml/dataset/dataset.csv
```

Derives a binary label per (zone, time-window): 1 if the ground-truth
occupant was in that zone for the window, 0 otherwise. Windows where more
than one tracked person is home are dropped (the single-occupant
methodology doesn't apply to them — see `docs/ARCHITECTURE.md`).

### 3. Train

```bash
python3 ml/train.py ml/dataset/dataset.csv -o ml/models/model.pkl
```

**Evaluation methodology, and why it's strict on purpose:** this project's
own history includes a presence classifier that looked like it worked
(AUC 0.78) purely because of a **time-drift confound** — occupied and empty
recordings happened to be captured in different sessions at different
times, and the model partly learned "time of day" instead of "occupancy."
`train.py` therefore:

- evaluates with **leave-one-session-out** cross-validation as the primary
  metric, never a random shuffle-split (a random split lets the model see
  minutes on both sides of a moment it should be predicting, which isn't a
  fair test and is exactly how the time-drift confound above got missed
  the first time),
- reports per-zone precision/recall/confusion matrices, not just one
  pooled accuracy number (RESULTS.md shows detection quality varies a lot
  by zone — a pooled metric would hide a zone that's silently failing),
- prints feature importances every run, so a suspiciously dominant feature
  (e.g. "hour of day") is visible immediately rather than discovered later
  the hard way.

### 4. Evaluate / use

```bash
python3 ml/evaluate.py ml/models/model.pkl ml/dataset/held_out_session.csv
```

## Files

| file | purpose |
|---|---|
| `features.py` | feature-column definitions + per-window feature aggregation |
| `model.py` | model factory (`HistGradientBoostingClassifier` default) |
| `dataset/build_dataset.py` | ground-truth JSONL(s) -> labeled feature table |
| `synth_data.py` | generates a synthetic ground-truth JSONL for smoke-testing the whole pipeline without real data |
| `train.py` | leave-one-session-out training + evaluation |
| `evaluate.py` | apply a saved model to a new session, with a time-of-day stratified check |

## Try it now, without real data

```bash
pip install -r ml/requirements.txt
python3 ml/synth_data.py -o /tmp/synth --sessions 4
python3 ml/dataset/build_dataset.py /tmp/synth/*.jsonl server/config/zone_links.example.json -o /tmp/dataset.csv
python3 ml/train.py /tmp/dataset.csv -o /tmp/model.pkl
```

This exercises every part of the pipeline end to end and is a reasonable
way to sanity-check a change to `features.py` or `model.py`, but **the
synthetic data's numbers should not be reported as this project's actual
model performance** — they're generated to be learnable by construction.
