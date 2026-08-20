#!/usr/bin/env python3
"""Query one or more FRITZ!Box routers over TR-064 for which WiFi band (2.4
vs 5 GHz) and RSSI every associated device is actually on. Home Assistant's
device_tracker only exposes WLAN-vs-LAN, not the band — and only the 2.4GHz
band shares a channel with an ESP-NOW mesh, so this is how you find out
whether a suspected interferer (smart speaker, appliance, phone) can
actually reach your sensing nodes at all. See docs/JOURNEY.md for a case
where this ruled out a whole set of suspected devices in one query.

Setup: pip install fritzconnection; create ~/.fritzbox_creds:
    host=192.168.1.1
    user=your-fritzbox-user
    pass=your-fritzbox-password
(repeat host/user/pass blocks for a second box, e.g. a mesh repeater)
Also enable "allow applications to access the FRITZ!Box" in
Heimnetz -> Netzwerk -> Netzwerkeinstellungen.

Usage: python3 fritz_wlan.py
"""
import os, json
from fritzconnection import FritzConnection
from fritzconnection.lib.fritzwlan import FritzWLAN

BAND = {1: "2.4GHz", 2: "5GHz", 3: "2.4GHz-guest", 4: "5GHz-guest"}

def load_boxes(path="~/.fritzbox_creds"):
    boxes, cur = [], {}
    for line in open(os.path.expanduser(path)):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1); k = k.strip().lower(); v = v.strip()
        if k == "host":
            if cur: boxes.append(cur)
            cur = {"host": v}
        elif k in ("user", "username"): cur["user"] = v
        elif k in ("pass", "password", "pw"): cur["pass"] = v
    if cur: boxes.append(cur)
    return boxes

def load_names(path="wifi_devices.json"):
    names = {}
    if os.path.exists(path):
        d = json.load(open(path))
        for dev in d.get("mesh_nodes", []) + d.get("devices", []):
            if dev.get("mac"):
                names[dev["mac"].upper()] = dev["name"]
    return names

def main():
    boxes = load_boxes()
    names = load_names()

    for box in boxes:
        print(f"\n########## Box {box['host']} ##########")
        try:
            fc = FritzConnection(address=box["host"], user=box.get("user"), password=box.get("pass"))
        except Exception as e:
            print("  connect/login failed:", e); continue
        for svc in (1, 2, 3, 4):
            try:
                info = FritzWLAN(fc, service=svc).get_hosts_info()
            except Exception:
                continue
            if not info: continue
            print(f"  --- {BAND.get(svc, str(svc))} ({len(info)} associated) ---")
            for d in info:
                mac = d.get("mac", "?"); sig = d.get("signal", "-"); spd = d.get("speed", "-")
                nm = names.get(mac.upper(), "?")
                print(f"    {mac:<18} {nm:<22} sig={sig!s:>4}  speed={spd!s:>5}  {d.get('name', '')[:22]}")

if __name__ == "__main__":
    main()
