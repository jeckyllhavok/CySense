#!/usr/bin/env python3
"""Mesh RTI v2 — regularisierte Tomographie-Inversion + Tracking.

Warum neu: der alte Solver hat pro gestörtem Link einen Gauß-Korridor ADDIERT.
Bei 28 Links im vollständigen Graphen stört EINE laufende Person viele Links
gleichzeitig -> viele Scheinpeaks ("4 Personen"), und alles staut sich im Flur,
weil dort die meisten Linien kreuzen.

Der richtige Ansatz (Wilson/Patwari RTI): ein VORWÄRTSMODELL y = W x lösen, das die
Link-Störungen y GEMEINSAM durch EIN Bild x (Dämpfungsfeld) erklärt. Eine Person =
ein Blob, egal wie viele Links sie stört. Wir nutzen die Gauss-Process-Form
    x = C Wᵀ (W C Wᵀ + σ² I)⁻¹ y
die nur eine 28×28-Matrix invertiert (n_links) -> stabil, schnell. C = räumliche
Glattheits-Kovarianz (exp), σ² = Regularisierung. Die schwere Vorberechnung (Π =
C Wᵀ (W C Wᵀ+σ²I)⁻¹, hängt NUR an der Geometrie) passiert einmalig; pro Frame nur
x = Π y (billig).

Dann eine TRACKING-Schicht: Detektionen über Frames verketten, erst nach CONFIRM
Treffern als Person melden -> transiente Geister verschwinden, Positionen glatt.

Hinweis: RTI misst BEWEGUNG. Stille/schlafende Personen sind praktisch unsichtbar
(das ist korrekt, kein Bug) — die fängt resp_detect.py über die Atmung. Ein ruhiges
Haus soll hier "leer/ruhig" zeigen und KEINE Geister erfinden.

Usage: python3 mesh_rti.py            # live, pro Sekunde
"""
import socket, time, struct, collections, json, os
import numpy as np

# ---------- Geometrie ----------
GEO = json.load(open(os.environ.get("CSI_GEOMETRY", "../config/csi_geometry.json")))
ROOM_POS = {n["room"]:(n["pos"][0],n["pos"][1]) for n in GEO["nodes"].values()}
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP_SUFFIX = {"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
ROOMS = list(ROOM_POS)

# ---------- Tuning ----------
WIN_S      = 1.0     # Frame-Länge (s)
HIST       = 90      # Baseline-Fenster (Frames) pro Link
Y_FLOOR    = 1.4     # ratio-Schwelle, ab der ein Link als "gestört" zählt (sonst y=0)
Y_CAP      = 25.0    # ratio-Kappung gegen Ausreißer
AV_FLOOR   = 15.0    # (ungenutzt seit Absolut-Umstellung)
ABS_FLOOR  = 60.0    # min. absolute Stoerung (cm - Leer-Boden), damit ein Link zaehlt
GRID_STEP  = 0.5     # Voxelgröße (m)
LAMBDA     = 0.55    # Ellipsen-Breite (Excess-Path, m) fürs Vorwärtsmodell
DELTA      = 0.75    # räumliche Korrelationslänge der Prior-Glattheit (m)
REG        = 1.2     # σ² relativ zur WCWt-Diagonale (hoch = glatter/weniger Geister)
# Detektion
ACT_MIN    = 0.6     # min. Bild-Maximum, damit überhaupt etwas gemeldet wird
DET_FRAC   = 0.45    # Peak-Schwelle als Anteil vom Bild-Maximum
NMS_R      = 1.7     # Non-Max-Suppression-Radius (m)
K_MAX      = 4       # max. gleichzeitige Detektionen
# Tracking
GATE       = 2.2     # max. Zuordnungsabstand Detektion<->Track (m)
CONFIRM    = 3       # Treffer bis ein Track als "Person" gilt
MAX_MISS   = 4       # Frames ohne Treffer bis ein Track stirbt
POS_EMA    = 0.45    # Positions-Glättung (0=träge, 1=sofort)

# ---------- Gitter ----------
xs = np.arange(0.0, 16.01, GRID_STEP); ys = np.arange(-0.5, 10.51, GRID_STEP)
GX, GY = np.meshgrid(xs, ys)            # (ny, nx)
NY, NX = GX.shape
vx = GX.ravel(); vy = GY.ravel(); NV = vx.size

# ---------- Vorwärtsmodell W (n_links × n_vox) ----------
LINKS = [(ROOMS[i], ROOMS[j]) for i in range(len(ROOMS)) for j in range(i+1, len(ROOMS))]
NL = len(LINKS)
W = np.zeros((NL, NV))
for k,(a,b) in enumerate(LINKS):
    ax,ay = ROOM_POS[a]; bx,by = ROOM_POS[b]
    d = np.hypot(bx-ax, by-ay)
    d1 = np.hypot(vx-ax, vy-ay); d2 = np.hypot(vx-bx, vy-by)
    excess = d1 + d2 - d
    taper = np.clip(1.0 - excess/LAMBDA, 0.0, 1.0)   # 1 auf der Linie -> 0 am Ellipsenrand
    W[k] = taper / np.sqrt(max(d, 0.5))

# ---------- Prior-Kovarianz + Projektionsoperator (einmalig) ----------
P = np.stack([vx, vy], 1)
Dvv = np.sqrt(((P[:,None,:]-P[None,:,:])**2).sum(-1))
C = np.exp(-Dvv/DELTA)                     # (NV × NV) räumliche Glattheit
CWt = C @ W.T                              # (NV × NL)
WCWt = W @ CWt                             # (NL × NL)
SIGMA2 = REG * np.mean(np.diag(WCWt))
PI = CWt @ np.linalg.inv(WCWt + SIGMA2*np.eye(NL))   # (NV × NL)  -> x = PI @ y

# fester Leer-Haus-Nullpunkt pro Link (CM-p60), gemessen bei leerem Haus -> robuste
# Ratio unabhaengig davon, wie viel gerade laeuft (loest den rollende-Baseline-Bug)
import os
FIXED_BASE = {}
try:
    _fb = json.load(open(os.environ.get("CSI_MOTION_BASELINE", "../config/mesh_baseline.json")))
    FIXED_BASE = {tuple(k.split("<->")): v for k, v in _fb.items()}
    print(f"Fester Leer-Baseline geladen: {len(FIXED_BASE)} Links", flush=True)
except Exception as e:
    print(f"(keine feste Baseline: {e} -> rollend)", flush=True)
def fixed_base(a,b): return FIXED_BASE.get((a,b)) or FIXED_BASE.get((b,a))

def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
def nearest(x,y): return min(ROOM_POS, key=lambda r:(ROOM_POS[r][0]-x)**2+(ROOM_POS[r][1]-y)**2)
def ampvar(amps):
    # COMMON-MODE-bereinigte Varianz: jedes Paket durch seinen Subcarrier-Mittelwert
    # teilen -> killt AGC-Gain-Spruenge (die das rohe amp_var aufblaehten). Validiert
    # an der Leer-Haus-Aufnahme (mean-Flachheit 3.24->1.99, rettet die Gain-Muell-Links).
    if len(amps) < 2: return 0.0
    L = max(set(len(a) for a in amps), key=[len(a) for a in amps].count)
    A = np.array([a for a in amps if len(a)==L]); act = A.mean(0) > 2.0
    if not act.any(): return 0.0
    Aa = A[:, act]
    m = Aa.mean(1, keepdims=True); m[m < 1e-6] = 1e-6
    return float((Aa/m).var(0).mean() * 1e4)

# ---------- Detektion aus dem Bild ----------
def detect(img):
    work = img.copy(); mx = work.max()
    if mx < ACT_MIN: return [], mx
    thr = max(ACT_MIN, DET_FRAC*mx); peaks = []
    for _ in range(K_MAX):
        iy,ix = np.unravel_index(work.argmax(), work.shape)
        v = work[iy,ix]
        if v < thr: break
        x,y = GX[iy,ix], GY[iy,ix]; peaks.append((x,y,float(v)))
        work[np.hypot(GX-x, GY-y) < NMS_R] = 0
    return peaks, mx

# ---------- Tracking ----------
tracks = []; next_id = 1
def track_update(dets):
    global tracks, next_id
    for t in tracks: t["matched"] = False
    dets = sorted(dets, key=lambda d:-d[2])
    for (x,y,s) in dets:
        best=None; bestd=GATE
        for t in tracks:
            if t["matched"]: continue
            dd = np.hypot(t["x"]-x, t["y"]-y)
            if dd < bestd: bestd=dd; best=t
        if best:
            best["x"] += POS_EMA*(x-best["x"]); best["y"] += POS_EMA*(y-best["y"])
            best["s"] = s; best["hits"] += 1; best["miss"] = 0; best["matched"] = True
        else:
            tracks.append({"id":next_id,"x":x,"y":y,"s":s,"hits":1,"miss":0,"matched":True}); next_id += 1
    alive=[]
    for t in tracks:
        if not t["matched"]:
            t["miss"] += 1
        if t["miss"] <= MAX_MISS: alive.append(t)
    tracks = alive
    return [t for t in tracks if t["hits"] >= CONFIRM and t["miss"] <= 1]

# ---------- Live ----------
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1); s.bind(("0.0.0.0",5006)); s.settimeout(0.5)
win = collections.defaultdict(list)                          # directed (rx,tx) -> [amp,...]
hist = collections.defaultdict(lambda: collections.deque(maxlen=HIST))   # undirected pair -> baseline hist
win_end = time.time() + WIN_S
print(f"Mesh-RTI v2 auf :5006 — {NL} Links, {NV} Voxel, σ²={SIGMA2:.2f}", flush=True)
print("pro Sekunde: bestätigte Personen (Tracking) + Aktivitätslevel", flush=True)
while True:
    try: pkt,_ = s.recvfrom(2048)
    except socket.timeout: pkt=None
    if pkt and len(pkt)>=23 and pkt[:4]==b"MESH":
        mm,pm = pkt[5:11], pkt[11:17]
        if mm[-2:].hex() in AP_SUFFIX or pm[-2:].hex() in AP_SUFFIX: continue
        g256,clen = struct.unpack_from("<HH", pkt, 19)
        csi = np.frombuffer(pkt[23:23+clen], dtype=np.int8).astype(np.float32); n=len(csi)//2
        amp = (g256/256.0)*np.sqrt(csi[0:2*n:2]**2 + csi[1:2*n:2]**2)
        win[(nm(mm),nm(pm))].append(amp)

    if time.time() >= win_end:
        # Messvektor y pro (ungerichtetem) Link
        y = np.zeros(NL)
        for k,(a,b) in enumerate(LINKS):
            avs = [ampvar(win[(a,b)]), ampvar(win[(b,a)])]
            avs = [v for v in avs if v>0]
            if not avs:
                hist[(a,b)].append(0.0); continue
            av = float(np.mean(avs)); h = hist[(a,b)]
            fb = fixed_base(a,b)
            if fb:                                    # fester Leer-Haus-Nullpunkt
                base = max(fb, 1.0)
            else:                                     # Fallback: rollend
                base = max(sorted(h)[len(h)*3//10] if len(h)>=8 else av, 1.0)
            h.append(av)
            # ABSOLUTE Stoerung (cm - Leer-Boden) statt Ratio: verhindert, dass
            # niedrig-basige Links (wz2) uebergewichten; folgt nachweislich der Route
            dabs = av - base
            if dabs >= ABS_FLOOR:
                y[k] = min(dabs/100.0, 20.0)
        # Inversion + Detektion + Tracking
        img = np.clip(PI @ y, 0, None).reshape(NY, NX)
        dets, act = detect(img)
        persons = track_update(dets)
        hh = time.strftime("%H:%M:%S")
        if persons:
            txt = "   ".join(f"#{t['id']}@({t['x']:4.1f},{t['y']:4.1f})~{nearest(t['x'],t['y']).upper()}" for t in persons)
            print(f"{hh} →  {len(persons)} Person(en):  {txt}   [akt {act:.1f}]", flush=True)
        else:
            tent = sum(1 for t in tracks if t['hits']<CONFIRM)
            tag = f"  ({tent} tentativ)" if tent else ""
            print(f"{hh} →  — ruhig —   [akt {act:.1f}]{tag}", flush=True)
        win = collections.defaultdict(list); win_end = time.time() + WIN_S
