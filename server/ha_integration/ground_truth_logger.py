#!/usr/bin/env python3
"""Continuous ground-truth logger for validating (and, later, training) the
CSI detectors: joins the CSI-derived motion + breathing signal per zone with
Home Assistant PIR state, phone-tracker presence, and an optional manual
"I'm in room X now" declaration, into one timestamped JSONL stream.

Designed for SINGLE-OCCUPANT sessions (see docs/ARCHITECTURE.md): when
exactly one person is home, their location is unambiguous at every instant
(PIR trail while moving, the declaration while still), so this script does
not attempt multi-person disambiguation — it logs `persons_home` so a
downstream consumer (ml/dataset/build_dataset.py) can simply discard any
window where more than one tracked person was present.

Manual declaration: write the current room name to a small text file
(`declared_room.txt` by default) whenever you change location and go still
— e.g. `echo office > declared_room.txt`. Only needed while still; while
moving, the PIR trail is ground truth on its own.

Usage:
    python3 ground_truth_logger.py --geometry ../config/csi_geometry.json \\
        --baseline ../config/mesh_baseline.json \\
        --breath-baseline ../config/mesh_breath_baseline.json \\
        --out ground_truth.jsonl [--duration 3600]

Requires: ~/.ha_token (a Home Assistant long-lived access token) and
HA_URL (env var or --ha-url) pointing at your Home Assistant instance.
"""
import argparse, collections, json, os, socket, sys, time
import numpy as np
import urllib.request

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from common.dsp import parse_packet, motion_variance, breathing_consensus  # noqa: E402

MESH_PORT = 5006
BREATH_WIN = 90.0     # seconds, rolling buffer for breathing FFT
MOTION_WIN = 3.0      # seconds, rolling buffer for motion variance
CYCLE = 5.0           # seconds between log lines


def ha_get(ha_url, token, entity_id):
    req = urllib.request.Request(f"{ha_url}/api/states/{entity_id}",
                                  headers={"Authorization": f"Bearer {token}"})
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return json.load(r)["state"]
    except Exception:
        return None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--geometry", required=True, help="csi_geometry.json (for room list)")
    ap.add_argument("--baseline", required=True, help="mesh_baseline.json (motion)")
    ap.add_argument("--breath-baseline", required=True, help="mesh_breath_baseline.json")
    ap.add_argument("--pir-entities", help="JSON file mapping room -> HA PIR entity_id")
    ap.add_argument("--person-entities", help="JSON file mapping person name -> HA device_tracker entity_id")
    ap.add_argument("--declared-room-file", default="declared_room.txt")
    ap.add_argument("--ha-url", default=os.environ.get("HA_URL", "http://homeassistant.local:8123"))
    ap.add_argument("--ha-token-file", default="~/.ha_token")
    ap.add_argument("--out", default="ground_truth.jsonl")
    ap.add_argument("--duration", type=int, default=3600)
    ap.add_argument("--session-label", default="unlabeled",
                     help="free-text tag written into every record, e.g. 'adult_single_occupant' or 'child_single_occupant'")
    args = ap.parse_args()

    geometry = json.load(open(args.geometry))
    rooms = sorted({n["room"] for n in geometry["nodes"].values()})
    motion_baseline = json.load(open(args.baseline))
    breath_baseline = {k: np.array(v) for k, v in json.load(open(args.breath_baseline)).items()}

    pir_map = json.load(open(args.pir_entities)) if args.pir_entities else {}
    person_map = json.load(open(args.person_entities)) if args.person_entities else {}
    token = None
    if pir_map or person_map:
        token = open(os.path.expanduser(args.ha_token_file)).read().strip()

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", MESH_PORT))
    sock.settimeout(0.3)

    motion_buf = collections.defaultdict(lambda: collections.deque())
    breath_buf = collections.defaultdict(lambda: collections.deque())
    out = open(args.out, "w")
    t_start = time.time()
    next_log = t_start + BREATH_WIN  # let the breathing window fill before the first record

    print(f"Ground-truth logger -> {args.out}  (rooms: {rooms}, session={args.session_label})", flush=True)
    while time.time() - t_start < args.duration:
        try:
            pkt, _ = sock.recvfrom(2048)
        except socket.timeout:
            pkt = None
        now = time.time()
        if pkt:
            parsed = parse_packet(pkt)
            if parsed:
                link = f"{parsed['my_mac'][-2:].hex()}<-{parsed['peer_mac'][-2:].hex()}"
                motion_buf[link].append((now, parsed["amp"]))
                breath_buf[link].append((now, parsed["amp"]))
        for dq in motion_buf.values():
            while dq and now - dq[0][0] > MOTION_WIN: dq.popleft()
        for dq in breath_buf.values():
            while dq and now - dq[0][0] > BREATH_WIN: dq.popleft()

        if now < next_log:
            continue
        next_log = now + CYCLE

        # NOTE: this uses raw MAC-suffix link keys, not resolved room names —
        # map link -> zone the same way server/breathing/presence_detect.py
        # does (a link belongs to whichever zone(s) its RX/TX endpoints are
        # part of; see tools/bistatic_planner.html's exported "coverage").
        record = {
            "t": round(now - t_start, 1),
            "wall_clock": time.strftime("%Y-%m-%dT%H:%M:%S"),
            "session": args.session_label,
            "links": {},
            "pir": {}, "persons_home": [],
            "declared_room": None,
        }
        for link, dq in motion_buf.items():
            if len(dq) < 5: continue
            amp = np.array([a for _, a in dq])
            mv = motion_variance(amp)
            base = motion_baseline.get(link.replace("<-", "<->")) or motion_baseline.get(
                "<->".join(reversed(link.split("<-")))) or 1.0
            record["links"].setdefault(link, {})["motion"] = round(mv - base, 1)
        for link, dq in breath_buf.items():
            if len(dq) < 200: continue
            t_arr = np.array([t for t, _ in dq])
            amp = np.array([a for _, a in dq])
            r = breathing_consensus(t_arr, amp)
            if r:
                record["links"].setdefault(link, {})["breath_bpm"] = round(r[0], 1)
                record["links"].setdefault(link, {})["breath_conf"] = round(r[1], 0)

        for room, entity in pir_map.items():
            record["pir"][room] = ha_get(args.ha_url, token, entity)
        for person, entity in person_map.items():
            if ha_get(args.ha_url, token, entity) == "home":
                record["persons_home"].append(person)
        if os.path.exists(args.declared_room_file):
            record["declared_room"] = open(args.declared_room_file).read().strip() or None

        out.write(json.dumps(record) + "\n")
        out.flush()

    print("done.", flush=True)


if __name__ == "__main__":
    main()
