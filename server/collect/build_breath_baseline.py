#!/usr/bin/env python3
"""Turn an empty-house spectral recording (mesh_spec_record.py output) into
the per-link, per-frequency-bin breathing baseline that breathing/*.py
subtract before looking for a breathing peak.

Why this matters: an empty link is NOT flat in the breathing band (0.15-0.55
Hz) — stationary devices, AGC gain-hunting on short/strong links, and plain
geometry all leave a non-uniform "floor" across frequency bins. Subtracting
the median empty-room spectrum per bin removes that floor so a real chest-
modulation peak has to rise above genuine silence, not above device noise.
See docs/JOURNEY.md for how a bare Google Home/fridge/PC red herring turned
out to actually be this uncorrected floor.

Usage:
    python3 build_breath_baseline.py breath_spec.jsonl -o mesh_breath_baseline.json
"""
import argparse, json
import numpy as np

def build(records):
    links = sorted({k for r in records for k in r.get("spec", {})})
    baseline = {}
    for link in links:
        spectra = np.array([r["spec"][link] for r in records if link in r["spec"]])
        baseline[link] = [round(float(x), 4) for x in np.median(spectra, axis=0)]
    return baseline

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", help="JSONL from mesh_spec_record.py, captured in an EMPTY room/house")
    ap.add_argument("-o", "--out", default="mesh_breath_baseline.json")
    args = ap.parse_args()

    records = [json.loads(line) for line in open(args.recording)]
    baseline = build(records)
    json.dump(baseline, open(args.out, "w"))

    n_bins = len(next(iter(baseline.values()))) if baseline else 0
    print(f"{len(records)} frames -> {len(baseline)} links x {n_bins} freq-bins -> {args.out}")

if __name__ == "__main__":
    main()
