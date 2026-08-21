#!/usr/bin/env python3
"""Geometry sweep runner for the bistatic CSI mesh.

Iterates over candidate TX (sender) sets, reconfigures the nodes over the air
(config-over-air on UDP :5008), measures each geometry back-to-back by counting
per-link packets on the CSI uplink (:5006), and reports which set gives the best
link coverage. Back-to-back measurement in one short session is deliberate: it
keeps all candidates in the same 2.4 GHz "radio weather", so differences reflect
geometry, not time-of-day congestion.

  ./sweep.py discover                 # map node name -> IP (ARP), show status
  ./sweep.py measure [secs]           # measure the CURRENT geometry only
  ./sweep.py run [secs]               # full sweep over TX_SETS below
  ./sweep.py restore                  # put every node back to role 'auto'

Notes:
  - Stop your live link monitor first if it holds :5006 (or read a forwarded
    copy with --port <n>).
  - TX nodes don't send CSI, so their IP isn't in the uplink; discovery uses an
    ARP sweep of the /24 matched against the known MACs below.
  - Per-link pps swings minute-to-minute with 2.4 GHz congestion even back-to-
    back, so use >= 60s per geometry (the default). For a close call, run the
    sweep twice and trust the ranking only where it's stable across both.
"""
import socket, sys, time, subprocess, json, os, re
from collections import defaultdict

# --- EDIT ME: your nodes, name -> full lower-case STA MAC (from each boot log) --
NODES = {
    "node-a": "11:11:11:11:11:11",   # EXAMPLE — replace with your own MACs
    "node-b": "22:22:22:22:22:22",
    "node-c": "33:33:33:33:33:33",
    "node-d": "44:44:44:44:44:44",
}
MAC2NAME = {m.lower(): n for n, m in NODES.items()}
SUF2NAME = {m.lower()[-5:]: n for n, m in NODES.items()}   # "xx:yy" suffix -> name

# --- candidate sender sets to sweep (edit freely) -------------------------------
# hz is auto-set so N_tx * hz stays ~100 pkt/s (keep the channel airtime constant).
TX_SETS = [
    ["node-a", "node-b"],            # baseline: two senders
    ["node-a", "node-b", "node-c"],  # a three-sender triangle
]

SUBNET = "192.168.1"           # EDIT ME: your /24
CMD_PORT  = 5008
CSI_PORT  = 5006
SOLID_PPS = 20                 # a link at >= this many pps counts as "solid"


# ---------------- discovery ----------------
def arp_sweep():
    """Ping-sweep the /24 to populate the neighbor table, then read it."""
    procs = [subprocess.Popen(["ping", "-c1", "-W1", f"{SUBNET}.{i}"],
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
             for i in range(1, 255)]
    for p in procs: p.wait()
    out = subprocess.run(["ip", "neigh"], capture_output=True, text=True).stdout
    mac2ip = {}
    for line in out.splitlines():
        m = re.search(r"(\d+\.\d+\.\d+\.\d+).*lladdr ([0-9a-f:]{17})", line)
        if m: mac2ip[m.group(2).lower()] = m.group(1)
    return mac2ip

def discover():
    mac2ip = arp_sweep()
    return {name: mac2ip[mac.lower()] for name, mac in NODES.items() if mac.lower() in mac2ip}


# ---------------- config-over-air ----------------
def cmd(ip, msg, tries=6):
    """Send a command and wait for the ack; UDP is lossy so retry a few times.
    Commands are safe to resend (PING is read-only; a repeated ROLE/HZ just sets
    the same value again)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.settimeout(0.5)
    reply = None
    for _ in range(tries):
        s.sendto(msg.encode(), (ip, CMD_PORT))
        try: reply = s.recvfrom(256)[0].decode(errors="replace"); break
        except socket.timeout: pass
        time.sleep(0.1)
    s.close(); return reply

def status(name2ip):
    return {name: (cmd(ip, "PING") or "(no reply)") for name, ip in sorted(name2ip.items())}

def apply_geometry(name2ip, tx_set, hz):
    """Set roles to match tx_set and beacon rate to hz; only touch nodes that
    need changing (avoids needless reboots), then wait for reboots."""
    changed = False
    cur = {n: (cmd(ip, "PING") or "") for n, ip in name2ip.items()}
    for name, ip in name2ip.items():
        want_tx = name in tx_set
        is_tx = "role=tx" in cur[name]
        if want_tx != is_tx:
            print(f"    {name}: -> {'TX' if want_tx else 'RX'}")
            cmd(ip, "ROLE tx" if want_tx else "ROLE rx"); changed = True
        if want_tx:
            m = re.search(r"hz=(\d+)", cur[name])
            if not m or int(m.group(1)) != hz:
                cmd(ip, f"HZ {hz}"); changed = True
    if changed:
        print("    waiting for reboots (8s)...")
        time.sleep(8)


# ---------------- measurement ----------------
def measure(secs, port=CSI_PORT):
    """Count CSI uplink packets per link for `secs`. Returns {rx<-tx: (pps,rssi)}."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        s.bind(("0.0.0.0", port))
    except OSError as e:
        print(f"  cannot bind :{port} ({e}). Stop your link monitor, or use --port.")
        sys.exit(1)
    s.settimeout(0.5)
    cnt = defaultdict(int); rssi = defaultdict(list)
    t0 = time.time()
    while time.time() - t0 < secs:
        try: pkt, _ = s.recvfrom(2048)
        except socket.timeout: continue
        if len(pkt) < 23 or pkt[:4] != b"MESH": continue
        my = pkt[5:11]; peer = pkt[11:17]           # my=RX, peer=TX
        r = pkt[17] - 256 if pkt[17] > 127 else pkt[17]
        rx = SUF2NAME.get("%02x:%02x" % (my[4], my[5]), "%02x%02x" % (my[4], my[5]))
        tx = SUF2NAME.get("%02x:%02x" % (peer[4], peer[5]), "%02x%02x" % (peer[4], peer[5]))
        link = f"{rx}<-{tx}"
        cnt[link] += 1; rssi[link].append(r)
    s.close()
    return {k: (cnt[k] / secs, sum(rssi[k]) / len(rssi[k])) for k in cnt}

def score(links):
    solid = sum(1 for (pps, _) in links.values() if pps >= SOLID_PPS)
    total = sum(pps for (pps, _) in links.values())
    return solid, total

def show_links(links):
    for link, (pps, r) in sorted(links.items(), key=lambda kv: -kv[1][0]):
        flag = "" if pps >= SOLID_PPS else "  (weak)"
        print(f"      {link:<16} {pps:5.1f} pps  {r:5.0f} dBm{flag}")


# ---------------- top level ----------------
def main():
    a = sys.argv[1:]
    port = CSI_PORT
    if "--port" in a:
        i = a.index("--port"); port = int(a[i+1]); del a[i:i+2]
    action = a[0] if a else "discover"

    if action == "discover":
        n2ip = discover()
        print(f"discovered {len(n2ip)}/{len(NODES)} nodes:")
        for name, r in status(n2ip).items():
            print(f"  {name:<8} {n2ip.get(name,'?'):<15} {r}")
        missing = set(NODES) - set(n2ip)
        if missing: print("  not found on the network:", ", ".join(sorted(missing)))
        return

    if action == "measure":
        secs = int(a[1]) if len(a) > 1 else 60
        print(f"measuring current geometry for {secs}s on :{port} ...")
        links = measure(secs, port); solid, total = score(links)
        show_links(links)
        print(f"  => {solid} solid links, {total:.0f} pps total")
        return

    if action == "restore":
        for name, ip in discover().items(): cmd(ip, "ROLE auto")
        print("all nodes set to role=auto (they reboot into the MAC-based default).")
        return

    if action == "run":
        secs = int(a[1]) if len(a) > 1 else 60
        n2ip = discover()
        print(f"discovered {len(n2ip)}/{len(NODES)} nodes")
        results = []
        for tx_set in TX_SETS:
            if not all(n in n2ip for n in tx_set):
                print(f"\n== skip {tx_set}: missing {set(tx_set) - set(n2ip)} ==")
                continue
            hz = max(10, round(100 / len(tx_set)))
            print(f"\n== geometry TX={tx_set}  hz={hz} ==")
            apply_geometry(n2ip, tx_set, hz)
            links = measure(secs, port); solid, total = score(links)
            show_links(links)
            print(f"  => {solid} solid links, {total:.0f} pps total")
            results.append({"tx": tx_set, "hz": hz, "solid": solid,
                            "total_pps": round(total),
                            "links": {k: round(v[0], 1) for k, v in links.items()}})
        results.sort(key=lambda r: (-r["solid"], -r["total_pps"]))
        print("\n===== ranking (best first) =====")
        for r in results:
            print(f"  {r['solid']:2d} solid  {r['total_pps']:5d} pps  TX={r['tx']}")
        path = os.path.expanduser(f"~/sweep_{time.strftime('%Y%m%d_%H%M%S')}.json")
        json.dump(results, open(path, "w"), indent=2)
        print(f"\nsaved {path}")
        print("run './sweep.py restore' to return every node to its default role.")
        return

    print(__doc__)

if __name__ == "__main__":
    main()
