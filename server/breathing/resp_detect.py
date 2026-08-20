#!/usr/bin/env python3
"""Mesh respiration detector — per-link breathing-rate from live CSI.

Listens to the mesh UDP stream (:5006), buffers the gain-compensated per-subcarrier
amplitude per link over a rolling window, and for each link estimates a breathing
rate. Pipeline (everything we learned from the failed attempts):
  gain compensation (packet gain) -> resample uniform -> COMMON-MODE removal
  (per-frame mean divide, kills residual AGC) -> per-subcarrier detrend+FFT ->
  1/f WHITENING -> cross-subcarrier CONSENSUS in the breathing band.
A real breather = many subcarriers agreeing on ONE frequency (0.15-0.5Hz = 9-30/min);
noise = scattered peaks. Prints, per link, the consensus BPM + confidence.

Usage: python3 resp_detect.py [link_filter]   e.g. resp_detect.py bedroom
The person must be roughly still (breathing = only motion) and ON a link whose
line crosses their chest. Run during real sleep on a bed-crossing link.
"""
import socket, time, struct, sys, collections
import numpy as np

LINKF = sys.argv[1] if len(sys.argv) > 1 else ""   # substring filter on link name
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP = {"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
WIN = 90.0          # rolling buffer seconds (freq resolution ~1/WIN)
FS = 10.0           # resample rate
BAND = (0.18, 0.55) # Hz -> 11..33 per min (untere Kante hoch: Drift raus)
PROM = 4.0          # per-subcarrier whitened-peak prominence to "vote"
def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
def smooth(p, w): k = np.ones(w)/w; return np.convolve(p, k, mode="same")

buf = collections.defaultdict(lambda: collections.deque())   # link -> deque[(t, ampvec)]
bpm_hist = collections.defaultdict(lambda: collections.deque(maxlen=8))  # per-link recent bpm for stability

def analyze(rows):
    t = np.array([r[0] for r in rows]); t = t - t[0]
    if t[-1] < 20: return None                     # need >=20s
    Ls = [len(r[1]) for r in rows]
    L = max(set(Ls), key=Ls.count)
    A = np.array([r[1] for r in rows if len(r[1]) == L]); tt = np.array([r[0] for r in rows if len(r[1]) == L]); tt -= tt[0]
    # keep strong subcarriers only
    sel = np.where(A.mean(0) > 3)[0]
    if len(sel) < 8: return None
    A = A[:, sel]
    # COMMON-MODE removal: divide each frame by its mean over subcarriers
    cm = A.mean(1, keepdims=True); cm[cm < 1e-6] = 1e-6; A = A / cm
    grid = np.arange(0, tt[-1], 1/FS); freqs = np.fft.rfftfreq(len(grid), 1/FS)
    band = (freqs >= BAND[0]) & (freqs <= BAND[1]); win = np.hanning(len(grid))
    votes = []
    for j in range(A.shape[1]):
        x = np.interp(grid, tt, A[:, j]); x = x - x.mean()
        if x.std() < 1e-9: continue
        x = x - np.polyval(np.polyfit(grid, x, 1), grid)
        P = np.abs(np.fft.rfft(x*win))**2
        Pw = P/(smooth(P, 31)+1e-9)
        pb = Pw[band]
        if pb.max() > PROM: votes.append(freqs[band][pb.argmax()])
    if len(votes) < 4: return (0, 0.0, len(votes))
    bins = np.arange(BAND[0], BAND[1], 0.017)
    h, _ = np.histogram(votes, bins=bins)
    top = h.max(); f = bins[h.argmax()] + 0.0085
    return (f*60, 100*top/len(votes), len(votes))     # bpm, consensus%, nvotes

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0", 5006)); s.settimeout(0.5)
last = time.time()
print(f"Atem-Detektor auf :5006  (Fenster {WIN:.0f}s, Band {BAND[0]*60:.0f}-{BAND[1]*60:.0f}/min)"
      + (f"  filter='{LINKF}'" if LINKF else ""), flush=True)
while True:
    try: pkt, _ = s.recvfrom(2048)
    except socket.timeout: pkt = None
    now = time.time()
    if pkt and len(pkt) >= 23 and pkt[:4] == b"MESH":
        mm, pm = pkt[5:11], pkt[11:17]
        if mm[-2:].hex() in AP or pm[-2:].hex() in AP:
            pass
        else:
            link = f"{nm(mm)}<-{nm(pm)}"
            if not LINKF or LINKF in link:
                g256, clen = struct.unpack_from("<HH", pkt, 19)
                csi = np.frombuffer(pkt[23:23+clen], dtype=np.int8).astype(np.float32); n = len(csi)//2
                amp = (g256/256.0)*np.sqrt(csi[0:2*n:2]**2 + csi[1:2*n:2]**2)
                buf[link].append((now, amp))
    # trim old
    for link, dq in buf.items():
        while dq and now - dq[0][0] > WIN: dq.popleft()
    if now - last >= 5:
        last = now
        print(f"── {time.strftime('%H:%M:%S')} ──", flush=True)
        any_ = False
        for link in sorted(buf, key=lambda k: -len(buf[k])):
            rows = list(buf[link])
            if len(rows) < 200: continue
            res = analyze(rows)
            if not res: continue
            bpm, conf, nv = res
            if conf >= 25 and BAND[0]*60 <= bpm <= BAND[1]*60:
                bpm_hist[link].append(bpm)
            hh = bpm_hist[link]; any_ = True
            if len(hh) >= 4:
                med = float(np.median(hh)); sd = float(np.std(hh))
                tag = (f" 🫁 STABIL ~{med:.0f}/min (±{sd:.1f})" if sd < 2.5
                       else f"  instabil (~{med:.0f}, ±{sd:.1f})")
            else:
                tag = "  (sammle Stabilität...)"
            print(f"  {link:<16} Konsens {conf:3.0f}%  akt~{bpm:4.1f}/min{tag}", flush=True)
        if not any_: print("  (Fenster füllt sich...)", flush=True)
