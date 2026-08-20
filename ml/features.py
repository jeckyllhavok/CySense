"""Feature engineering: turns a short window of ground_truth_logger.py
records for one zone into a single feature vector.

These features are deliberately the same signals the rule-based detectors
already compute (motion variance vs. baseline, breathing consensus/rate) —
see ml/README.md for why: the classifier's job is to learn how to *combine*
proven signals, not to reinvent signal processing from raw CSI on a much
smaller dataset than that would need to generalize.
"""
import numpy as np

FEATURE_NAMES = [
    "motion_max", "motion_mean", "motion_frac_active",
    "breath_conf_mean", "breath_conf_max", "breath_bpm_median",
    "breath_bpm_std", "breath_n_strong", "breath_frac_active",
    "hour_sin", "hour_cos",
]

MOTION_ACTIVE_THRESHOLD = 30.0   # arbitrary-unit motion-variance-above-baseline to count as "active"
BREATH_STRONG_CONF = 40.0        # consensus %, matches server/breathing/presence_detect.py's CONF


def aggregate_window(records: list[dict], zone_links: list[str]) -> dict | None:
    """records: consecutive ground_truth_logger.py JSON records covering the
    window you want a feature vector for. zone_links: which link keys
    belong to this zone (server/config/zone_links.json). Returns None if
    none of the zone's links had any data in this window."""
    motions, confs, bpms_strong, wall_clocks = [], [], [], []

    for rec in records:
        for link in zone_links:
            entry = rec.get("links", {}).get(link)
            if not entry:
                continue
            if "motion" in entry:
                motions.append(entry["motion"])
            if "breath_conf" in entry:
                confs.append(entry["breath_conf"])
                if entry["breath_conf"] >= BREATH_STRONG_CONF and "breath_bpm" in entry:
                    bpms_strong.append(entry["breath_bpm"])
        if "wall_clock" in rec:
            wall_clocks.append(rec["wall_clock"])

    if not motions and not confs:
        return None

    motions = np.array(motions) if motions else np.array([0.0])
    confs = np.array(confs) if confs else np.array([0.0])

    hour = 12.0
    if wall_clocks:
        hh, mm = wall_clocks[len(wall_clocks) // 2].split("T")[1].split(":")[:2]
        hour = int(hh) + int(mm) / 60.0
    hour_rad = 2 * np.pi * hour / 24.0

    return {
        "motion_max": float(motions.max()),
        "motion_mean": float(motions.mean()),
        "motion_frac_active": float((motions > MOTION_ACTIVE_THRESHOLD).mean()),
        "breath_conf_mean": float(confs.mean()),
        "breath_conf_max": float(confs.max()),
        "breath_bpm_median": float(np.median(bpms_strong)) if bpms_strong else 0.0,
        "breath_bpm_std": float(np.std(bpms_strong)) if len(bpms_strong) >= 2 else 99.0,  # high = "unknown/scattered", matches empty-link behavior
        "breath_n_strong": len(bpms_strong),
        "breath_frac_active": float((confs >= BREATH_STRONG_CONF).mean()),
        "hour_sin": float(np.sin(hour_rad)),
        "hour_cos": float(np.cos(hour_rad)),
    }
