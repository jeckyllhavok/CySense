#!/usr/bin/env python3
"""Turn an empty-house recording (mesh_record2.py output) into the fixed
per-link motion baseline that motion/mesh_rti.py subtracts against.

Why a FIXED baseline instead of a rolling one: a rolling baseline drifts
upward during sustained motion (e.g. someone walking for a while raises its
own reference level), which silently desensitizes the detector. Measuring
once against a genuinely empty room and freezing that value avoids it —
see docs/JOURNEY.md for how this was discovered.

Usage:
    python3 build_motion_baseline.py still_record.jsonl -o mesh_baseline.json

Re-run this whenever the RF environment changes: nodes moved, cases added,
furniture rearranged, PSUs swapped. Point-in-time calibration, not "set and
forget" — see docs/CALIBRATION.md.
"""
import argparse, json
import numpy as np

def build(records, percentile=60.0):
    links = sorted({k for r in records for k in r.get("cm", {})})
    baseline = {}
    for link in links:
        values = np.array([r["cm"][link] for r in records if link in r["cm"]])
        baseline[link] = round(float(np.percentile(values, percentile)), 2)
    return baseline

def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recording", help="JSONL from mesh_record2.py, captured in an EMPTY room/house")
    ap.add_argument("-o", "--out", default="mesh_baseline.json")
    ap.add_argument("--percentile", type=float, default=60.0,
                     help="baseline percentile per link (default: 60th)")
    args = ap.parse_args()

    records = [json.loads(line) for line in open(args.recording)]
    baseline = build(records, args.percentile)
    json.dump(baseline, open(args.out, "w"), indent=1)

    print(f"{len(records)} frames -> {len(baseline)} links -> {args.out}")
    for link, val in sorted(baseline.items(), key=lambda kv: kv[1]):
        print(f"  {link:<20} {val:8.1f}")

if __name__ == "__main__":
    main()
