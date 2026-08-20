#!/usr/bin/env python3
"""Live Mesh-Link-Monitor — für die Platzierungs-Optimierung.

Bindet den Mesh-UDP-Stream (:5006), leitet jedes Paket an 127.0.0.1:5007 weiter
(damit resp_detect.py / RTI-Tools parallel weiterlaufen), und zeigt alle ~2s ein
Live-Dashboard: welche Links existieren (pps + RSSI + amp_var), ob das Mesh EINE
Komponente ist oder noch in Inseln zerfällt, und was ein Fokus-Node gerade sieht.

Benutzung beim Umstecken:
    python3 mesh_linkmon.py           # normal
    python3 mesh_linkmon.py wz2       # wz2 als Fokus-Node (default: wz2)
Move a node, watch the terminal -> "connected components" + "sees:" list
= Brücke steht. Kein Walk-Test nötig.
"""
import socket, time, struct, sys, collections, os, json
import numpy as np

FOCUS = sys.argv[1] if len(sys.argv) > 1 else "wz2"
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP = {"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
FWD = ("127.0.0.1", 5007)     # Weiterleitung für parallele Tools
WIN = 8.0                     # Rolling-Fenster (s) für pps/amp_var
STRONG = 8.0                  # pps >= STRONG  -> solider Link
MARGINAL = 1.5                # STRONG > pps >= MARGINAL -> wackelig (Brücken-Gefahr)

def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())

# per gerichtetem Link: deque[(t, mean_amp)], letzter rssi
buf = collections.defaultdict(lambda: collections.deque())
lastrssi = {}

# optionale Geometrie für Coverage (Raum->pos); nur sekundär
GEO = {}
gp = os.path.expanduser("~/csi_geometry.json")
ROOM_OF_NODE = {"1":"bedroom","2":"living","3":"kids","4":"hallway","5":"office","6":"kitchen","7":"bathroom","8":"living2"}  # EDIT ME
if os.path.exists(gp):
    try:
        j = json.load(open(gp))
        for nid, nd in j.get("nodes", {}).items():
            r = ROOM_OF_NODE.get(str(nid))
            p = nd.get("pos") if isinstance(nd, dict) else nd
            if r and p: GEO[r] = (float(p[0]), float(p[1]))
    except Exception:
        GEO = {}

def find(par, x):
    while par[x] != x: par[x] = par[par[x]]; x = par[x]
    return x

def components(nodes, edges):
    par = {n: n for n in nodes}
    for a, b in edges:
        if a in par and b in par:
            ra, rb = find(par, a), find(par, b)
            if ra != rb: par[ra] = rb
    comp = collections.defaultdict(list)
    for n in nodes: comp[find(par, n)].append(n)
    return sorted(comp.values(), key=len, reverse=True)

s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
s.bind(("0.0.0.0", 5006)); s.settimeout(0.3)
fwd = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
last = time.time()
print(f"Mesh-Link-Monitor auf :5006  (Fokus-Node: {FOCUS}, Fenster {WIN:.0f}s)  Strg-C zum Beenden", flush=True)

while True:
    try:
        pkt, _ = s.recvfrom(2048)
    except socket.timeout:
        pkt = None
    now = time.time()
    if pkt and len(pkt) >= 23 and pkt[:4] == b"MESH":
        try: fwd.sendto(pkt, FWD)
        except OSError: pass
        mm, pm = pkt[5:11], pkt[11:17]
        rssi = struct.unpack_from("b", pkt, 17)[0]
        g256, clen = struct.unpack_from("<HH", pkt, 19)
        a, b = nm(mm), nm(pm)
        link = f"{a}<-{b}"
        n = clen // 2
        if n > 0 and 23 + clen <= len(pkt):
            csi = np.frombuffer(pkt[23:23+clen], dtype=np.int8).astype(np.float32)
            amp = (g256/256.0)*np.sqrt(csi[0:2*n:2]**2 + csi[1:2*n:2]**2)
            buf[link].append((now, float(amp.mean())))
        lastrssi[link] = rssi

    # trim
    for dq in buf.values():
        while dq and now - dq[0][0] > WIN: dq.popleft()

    if now - last >= 2.0:
        last = now
        if sys.stdout.isatty(): os.system("clear")
        print(f"── Mesh-Link-Monitor  {time.strftime('%H:%M:%S')}  (Fenster {WIN:.0f}s) ──\n")
        # Link-Statistiken
        stats = {}
        for link, dq in buf.items():
            if not dq: continue
            pps = len(dq)/WIN
            amps = np.array([x[1] for x in dq])
            av = float(amps.var()) if len(amps) > 3 else 0.0
            stats[link] = (pps, lastrssi.get(link, 0), av)

        # Node-Node-Kanten (AP raus) für Komponenten + Dichte
        node_names = set()
        edges = set()
        edge_pps = {}
        for link, (pps, rssi, av) in stats.items():
            a, b = link.split("<-")
            if a in AP or b in AP: continue   # AP-Links raus (nm() gibt für APs den hex-suffix)
            if a in NAMES.values(): node_names.add(a)
            if b in NAMES.values(): node_names.add(b)
            if pps >= MARGINAL and a in NAMES.values() and b in NAMES.values():
                key = tuple(sorted((a, b)))
                edges.add(key)
                edge_pps[key] = max(edge_pps.get(key, 0), pps)
        all_nodes = set(NAMES.values())
        seen = node_names & all_nodes

        # KOMPONENTEN
        comps = components(seen, edges) if seen else []
        if len(comps) <= 1:
            print(f"  🔗 {len(comps)} Komponente — Mesh ist ZUSAMMENHÄNGEND" if comps else "  (noch keine Links)")
        else:
            print(f"  ⚠  {len(comps)} INSELN — noch nicht verbunden:")
            for c in comps:
                print(f"       • {', '.join(sorted(c))}")
        # Link-Dichte
        npos = len(all_nodes)
        maxpairs = npos*(npos-1)//2
        strong_edges = [e for e in edges if edge_pps[e] >= STRONG]
        print(f"  Links: {len(strong_edges)} solide / {len(edges)} inkl. wackelig   "
              f"(Dichte {100*len(edges)/max(1,maxpairs):.0f}% von {maxpairs} möglichen)\n")

        # FOKUS-NODE: was sieht er?
        seen_by_focus = []
        for (a, b), pp in edge_pps.items():
            other = b if a == FOCUS else (a if b == FOCUS else None)
            if other:
                tag = "●" if pp >= STRONG else "◌"
                seen_by_focus.append((pp, f"{tag} {other} ({pp:.0f}pps)"))
        seen_by_focus.sort(reverse=True)
        if seen_by_focus:
            print(f"  ➤ {FOCUS} sieht: " + "  ".join(x[1] for x in seen_by_focus))
        else:
            print(f"  ➤ {FOCUS} sieht: — (noch keine Links)")
        print()

        # Alle Links, sortiert nach pps
        print(f"  {'LINK':<18}{'pps':>6}{'RSSI':>7}{'amp_var':>10}")
        for link, (pps, rssi, av) in sorted(stats.items(), key=lambda kv: -kv[1][0]):
            a, b = link.split("<-")
            mark = " " if (a in NAMES.values() and b in NAMES.values()) else "·"  # · = AP-Link
            hot = "🔥" if av > 30 else ""
            bar = "▓" if pps >= STRONG else ("░" if pps >= MARGINAL else " ")
            print(f" {mark}{link:<17}{pps:6.1f}{rssi:7d}{av:10.1f} {bar}{hot}", flush=True)
