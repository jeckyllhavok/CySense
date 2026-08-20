# Server

Python, runs on whatever collects the mesh's UDP CSI stream — a Raspberry Pi
in the reference deployment, but anything on the LAN with a spare UDP port
5006 works.

**A structural note**: most scripts here are intentionally self-contained
single files (each has its own copy of the CSI parsing / common-mode-
removal / breathing-consensus logic) rather than importing a shared
library. That's a deliberate choice, not an oversight — during development
these get `scp`'d to a headless collector and run individually over SSH one
at a time, and a shared-import dependency would need distributing too. The
newer components (`ha_integration/ground_truth_logger.py`, `ml/`) import
the same logic from `common/dsp.py` instead — treat that module as the
canonical reference if the two ever drift, and prefer importing from it in
anything new. See `docs/JOURNEY.md` for how this logic evolved and why each
step (gain compensation, common-mode removal, absolute vs. ratio baseline)
was necessary.

## Layout

| dir | purpose |
|---|---|
| `collect/` | raw CSI recorders + baseline-calibration builders (run these with an empty house — see `docs/CALIBRATION.md`) |
| `motion/` | `mesh_rti.py` — the RTI motion solver |
| `breathing/` | `resp_detect.py` (per-link breathing consensus), `presence_detect.py` (calibrated binary presence), `presence_record.py` (empty-house calibration recorder) |
| `ha_integration/` | Home Assistant / FritzBox tooling: `ground_truth_logger.py` (validation + future ML training data), `fritz_wlan.py`/`fritz_sync.py` (2.4GHz interference audit — see `docs/JOURNEY.md`, "A wrong hypothesis, killed in thirty seconds") |
| `diagnostics/` | `diag_gain.py` — AGC/gain-hunting diagnostic for a suspect link |
| `common/` | shared DSP primitives (see note above) |
| `config/` | `*.example.json` — copy to the real filename and fill in your own home; never commit the real ones (see repo-root `.gitignore`) |

## Every script here needs your own `NAMES`/`ZONES`/`AP` values

Every script has a `NAMES = {...}` dict mapping each node's MAC-address
suffix to a room name, marked `# EDIT ME`. Find your own nodes' MACs from
the firmware boot log (`ROLE = ... mac=...`) or `esptool.py read_mac`, and
fill these in identically across every script before running anything —
mismatched room names between scripts will silently produce nonsense
output, not an error.
