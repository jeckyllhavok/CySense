#!/usr/bin/env python3
"""Turn one or more ground_truth_logger.py JSONL recordings into a labeled,
per-zone, per-time-window feature table ready for ml/train.py.

Ground-truth room derivation (single-occupant methodology, see
docs/ARCHITECTURE.md): a manual declaration always wins; failing that, the
most recently triggered PIR's room is treated as "occupied" and HELD until
either another PIR fires or a new declaration is made — this is exactly the
PIR-containment trick that solves PIR's blind spot for a still person (PIR
itself goes silent the moment someone stops moving; holding the last-known
room bridges that gap). Windows where more than one tracked person is home
are dropped entirely: the single-occupant assumption the whole labeling
scheme rests on doesn't hold there.

Usage:
    python3 build_dataset.py ground_truth_*.jsonl zone_links.json -o dataset.csv
"""
import argparse, glob, json, os, sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from features import FEATURE_NAMES, aggregate_window  # noqa: E402

WINDOW_SEC = 90.0   # matches the breathing detector's analysis window
STEP_SEC = 15.0


def derive_room_trail(records):
    """Returns a list parallel to `records` of the inferred ground-truth
    room at each record's timestamp, per the containment rule above."""
    current = None
    trail = []
    for rec in records:
        if rec.get("declared_room"):
            current = rec["declared_room"]
        else:
            fired = [room for room, state in rec.get("pir", {}).items() if state == "on"]
            if fired:
                current = fired[-1]
            # else: hold `current` — this is the containment step
        trail.append(current)
    return trail


def infer_person_type(path: str) -> str:
    name = os.path.basename(path).lower()
    if "child" in name or "kid" in name:
        return "child"
    if "adult" in name:
        return "adult"
    return "unknown"


def build(paths, zone_links: dict):
    rows = []
    for path in paths:
        records = [json.loads(line) for line in open(path)]
        if not records:
            continue
        room_trail = derive_room_trail(records)
        session_id = os.path.splitext(os.path.basename(path))[0]
        person_type = infer_person_type(path)

        t0 = records[0]["t"]
        t_end = records[-1]["t"]
        window_start = t0
        while window_start + WINDOW_SEC <= t_end:
            window_end = window_start + WINDOW_SEC
            window_records, window_rooms, window_persons = [], [], []
            for rec, room in zip(records, room_trail):
                if window_start <= rec["t"] <= window_end:
                    window_records.append(rec)
                    window_rooms.append(room)
                    window_persons.append(len(rec.get("persons_home", [])))
            window_start += STEP_SEC
            if not window_records:
                continue
            if max(window_persons, default=0) > 1:
                continue  # multi-occupant window: ground truth ambiguous, skip
            ground_truth_room = window_rooms[-1]  # room at the end of the window
            if ground_truth_room is None:
                continue  # no PIR trail or declaration yet at all

            for zone, links in zone_links.items():
                feats = aggregate_window(window_records, links)
                if feats is None:
                    continue
                row = {
                    "session": session_id,
                    "person_type": person_type,
                    "t": round(window_end, 1),
                    "zone": zone,
                    "label": int(ground_truth_room == zone),
                    **feats,
                }
                rows.append(row)
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("recordings", nargs="+", help="ground_truth_logger.py JSONL file(s), globs OK")
    ap.add_argument("zone_links", help="zone_links.json: zone -> [link, ...]")
    ap.add_argument("-o", "--out", default="dataset.csv")
    args = ap.parse_args()

    paths = []
    for pattern in args.recordings:
        paths.extend(sorted(glob.glob(pattern)) or [pattern])
    zone_links = json.load(open(args.zone_links))
    zone_links = {k: v for k, v in zone_links.items() if not k.startswith("_")}

    rows = build(paths, zone_links)
    if not rows:
        print("No rows produced — check that your recordings have PIR/declaration "
              "data and that zone_links.json's link keys match the recordings.", file=sys.stderr)
        sys.exit(1)

    import pandas as pd
    df = pd.DataFrame(rows)
    cols = ["session", "person_type", "t", "zone", "label"] + FEATURE_NAMES
    df = df[cols]
    df.to_csv(args.out, index=False)

    print(f"{len(df)} rows, {df['session'].nunique()} session(s), "
          f"{df['zone'].nunique()} zone(s) -> {args.out}")
    print(df.groupby(["zone"])["label"].agg(["count", "mean"]).rename(columns={"mean": "positive_rate"}))


if __name__ == "__main__":
    main()
