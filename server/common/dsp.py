"""Shared CSI signal-processing primitives.

Used by the newer components (ground_truth_logger.py, ml/features.py). The
older per-detector scripts under server/motion and server/breathing
intentionally keep their own copies of this logic rather than importing it:
they're deployed individually (scp'd to a headless collector and run over
SSH one at a time — see docs/ARCHITECTURE.md), so being self-contained,
single-file scripts is a real operational property, not just duplication.
Treat this module as the canonical reference implementation if the two ever
drift, and as the base for anything new.
"""
import struct
import numpy as np

MESH_MAGIC = b"MESH"
AP_MAC_SUFFIXES = {"62b9", "d150"}  # override per-deployment: router MACs, not mesh nodes


def parse_packet(pkt: bytes):
    """Decode one MESH UDP packet. Returns None if malformed or from a
    non-mesh sender (a home router's own beacon, filtered by MAC suffix)."""
    if len(pkt) < 23 or pkt[:4] != MESH_MAGIC:
        return None
    my_mac, peer_mac = pkt[5:11], pkt[11:17]
    if my_mac[-2:].hex() in AP_MAC_SUFFIXES or peer_mac[-2:].hex() in AP_MAC_SUFFIXES:
        return None
    rssi = struct.unpack_from("b", pkt, 17)[0]
    channel = pkt[18]
    gain_x256, csi_len = struct.unpack_from("<HH", pkt, 19)
    if 23 + csi_len > len(pkt):
        return None
    csi = np.frombuffer(pkt[23:23 + csi_len], dtype=np.int8).astype(np.float32)
    n = len(csi) // 2
    amp = (gain_x256 / 256.0) * np.sqrt(csi[0:2 * n:2] ** 2 + csi[1:2 * n:2] ** 2)
    return {"my_mac": my_mac, "peer_mac": peer_mac, "rssi": rssi, "channel": channel, "amp": amp}


def common_mode_removed(amp_frames: np.ndarray, min_mean: float = 3.0):
    """amp_frames: (n_frames, n_subcarriers) gain-compensated amplitude.
    Keeps only subcarriers with mean amplitude above the noise floor, then
    divides every frame by its own cross-subcarrier mean. This single step
    is what turned AGC gain-hunting artifacts (an empty link reading up to
    4500+ on a raw amplitude variance) into usable signal — see
    docs/JOURNEY.md, "Common-mode removal." Returns (None, None) if too few
    subcarriers survive the noise-floor cut.
    """
    active = np.where(amp_frames.mean(0) > min_mean)[0]
    if len(active) < 8:
        return None, None
    a = amp_frames[:, active]
    frame_mean = a.mean(1, keepdims=True)
    frame_mean[frame_mean < 1e-6] = 1e-6
    return a / frame_mean, active


def motion_variance(amp_frames: np.ndarray, min_mean: float = 3.0) -> float:
    """Single-number motion metric for one link over one short window:
    mean, across subcarriers, of the common-mode-removed variance. Compare
    against a FIXED empty-house baseline (build_motion_baseline.py) using
    absolute difference, not a ratio — see docs/JOURNEY.md for why a
    rolling/ratio baseline was tried first and rejected."""
    cm, _ = common_mode_removed(amp_frames, min_mean)
    if cm is None:
        return 0.0
    return float(cm.var(0).mean() * 1e4)


def smooth(power_spectrum: np.ndarray, window: int) -> np.ndarray:
    kernel = np.ones(window) / window
    return np.convolve(power_spectrum, kernel, mode="same")


def breathing_consensus(times: np.ndarray, amp_frames: np.ndarray, *,
                         fs: float = 10.0, band=(0.18, 0.55), prominence: float = 4.0,
                         min_mean: float = 3.0):
    """Cross-subcarrier breathing-rate consensus over one analysis window.

    Pipeline: common-mode removal -> resample to a uniform grid -> per-
    subcarrier detrend + Hann-windowed FFT -> 1/f-whiten (divide by a
    smoothed copy of its own spectrum) -> each subcarrier "votes" for its
    strongest peak inside `band` if that peak stands out above `prominence`
    -> histogram the votes. Many subcarriers agreeing on one frequency is a
    real periodic chest-wall modulation; scattered votes are noise.

    Returns (bpm, consensus_pct, n_votes) or None if the window is too
    short or too few subcarriers survive.
    """
    t = times - times[0]
    if t[-1] < 20:
        return None
    cm, active = common_mode_removed(amp_frames, min_mean)
    if cm is None:
        return None

    grid = np.arange(0, t[-1], 1 / fs)
    freqs = np.fft.rfftfreq(len(grid), 1 / fs)
    in_band = (freqs >= band[0]) & (freqs <= band[1])
    window = np.hanning(len(grid))

    votes = []
    for j in range(cm.shape[1]):
        x = np.interp(grid, t, cm[:, j])
        x = x - x.mean()
        if x.std() < 1e-9:
            continue
        x = x - np.polyval(np.polyfit(grid, x, 1), grid)  # detrend
        power = np.abs(np.fft.rfft(x * window)) ** 2
        whitened = power / (smooth(power, 31) + 1e-9)
        band_power = whitened[in_band]
        if band_power.max() > prominence:
            votes.append(freqs[in_band][band_power.argmax()])

    if len(votes) < 4:
        return (0.0, 0.0, len(votes))
    bins = np.arange(band[0], band[1], 0.017)
    hist, _ = np.histogram(votes, bins=bins)
    top = hist.max()
    peak_freq = bins[hist.argmax()] + (bins[1] - bins[0]) / 2
    return (float(peak_freq * 60), 100.0 * top / len(votes), len(votes))
