#!/usr/bin/env python3
"""Generate a synthetic ground_truth_logger.py-shaped JSONL dataset, purely
to smoke-test the dataset builder / training pipeline end to end without
real captures. See ml/README.md — do not report metrics from this data as
real system performance; it's generated to be learnable by construction.

Simulates a single occupant wandering between zones: a short "walking"
burst (motion signal active, PIR fires once at the room transition) then
settling into stillness, at which point the zone's dedicated link locks
onto a consistent breathing rate (std ~1.5-2.5, matching real occupied-link
behavior from docs/RESULTS.md) while every other zone's link shows
scattered noise (peaks appear often but at random rates, std ~5-6,
matching the real empty-link behavior that made naive peak-detection
useless — see docs/JOURNEY.md).

Usage: python3 synth_data.py -o /tmp/synth --sessions 4 --duration 1800
"""
import argparse, json, os, random

ZONES = ["bedroom", "living", "kids"]
LINKS = {"bedroom": "a1b2<-c3d4", "living": "e5f6<-c3d4", "kids": "1122<-c3d4"}
ZONE_RATE = {"bedroom": 14.0, "living": 16.0, "kids": 21.0}  # child (kids) breathes faster


def simulate_session(duration, seed, person_type):
    rng = random.Random(seed)
    records = []
    t = 0.0
    zone = rng.choice(ZONES)
    state = "still"       # "walking" | "still"
    state_left = rng.uniform(60, 240)
    just_entered = True

    while t < duration:
        if state_left <= 0:
            if state == "still":
                state = "walking"; state_left = rng.uniform(3, 8)
                zone = rng.choice([z for z in ZONES if z != zone])
                just_entered = True
            else:
                state = "still"; state_left = rng.uniform(60, 300)

        record = {"t": round(t, 1),
                   "wall_clock": f"2026-01-01T{int(t // 3600) % 24:02d}:{int((t % 3600) // 60):02d}:{int(t % 60):02d}",
                   "session": f"{person_type}_synth", "links": {},
                   "pir": {}, "persons_home": ["subject"], "declared_room": None}

        for z, link in LINKS.items():
            entry = {}
            if z == zone and state == "walking":
                entry["motion"] = rng.uniform(40, 400)
            else:
                entry["motion"] = rng.uniform(-5, 15)  # near-baseline noise
            if z == zone and state == "still":
                entry["breath_conf"] = rng.uniform(45, 95)
                entry["breath_bpm"] = round(rng.gauss(ZONE_RATE[z], 1.8), 1)
            else:
                # empty-link behavior from real calibration: peaks appear often,
                # but scattered across the whole band
                entry["breath_conf"] = rng.uniform(20, 85)
                entry["breath_bpm"] = round(rng.uniform(9, 33), 1)
            record["links"][link] = entry

        if just_entered and state == "walking":
            record["pir"] = {r: ("on" if r == zone else "off") for r in ZONES}
            just_entered = False

        records.append(record)
        dt = 5.0
        t += dt
        state_left -= dt

    return records


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-o", "--out-dir", default="synth_data")
    ap.add_argument("--sessions", type=int, default=4)
    ap.add_argument("--duration", type=float, default=1800, help="seconds per session")
    args = ap.parse_args()

    os.makedirs(args.out_dir, exist_ok=True)
    for i in range(args.sessions):
        person_type = "adult" if i % 2 == 0 else "child"
        records = simulate_session(args.duration, seed=i, person_type=person_type)
        path = os.path.join(args.out_dir, f"{person_type}_synth_{i}.jsonl")
        with open(path, "w") as f:
            for r in records:
                f.write(json.dumps(r) + "\n")
        print(f"wrote {path} ({len(records)} records)")


if __name__ == "__main__":
    main()
