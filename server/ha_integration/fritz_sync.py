#!/usr/bin/env python3
"""Refresh wifi_devices.json with live band/RSSI/box info from fritz_wlan.py,
so your 2.4GHz-interference inventory stays current without re-typing it.
Marks each device interference_suspect=True only if it's actually on 2.4GHz
-- BLE devices (toothbrushes, some wearables) are flagged separately since
TR-064 can't see them at all; note that in the device's "radio" field.

Usage: python3 fritz_sync.py wifi_devices.json
"""
import os, sys, json
from fritzconnection import FritzConnection
from fritzconnection.lib.fritzwlan import FritzWLAN

BAND = {1: "2.4GHz", 2: "5GHz", 3: "2.4GHz-guest", 4: "5GHz-guest"}

def load_boxes(path="~/.fritzbox_creds"):
    boxes, cur = [], {}
    for line in open(os.path.expanduser(path)):
        line = line.strip()
        if "=" not in line or line.startswith("#"): continue
        k, v = line.split("=", 1); k = k.strip().lower(); v = v.strip()
        if k == "host":
            if cur: boxes.append(cur)
            cur = {"host": v}
        elif k in ("user", "username"): cur["user"] = v
        elif k in ("pass", "password", "pw"): cur["pass"] = v
    if cur: boxes.append(cur)
    return boxes

def main():
    path = sys.argv[1] if len(sys.argv) > 1 else "wifi_devices.json"
    boxes = load_boxes()

    seen = {}
    for box in boxes:
        try:
            fc = FritzConnection(address=box["host"], user=box.get("user"), password=box.get("pass"))
        except Exception as e:
            print("skip", box["host"], e); continue
        for svc in (1, 2, 3, 4):
            try:
                info = FritzWLAN(fc, service=svc).get_hosts_info()
            except Exception:
                continue
            for d in info:
                mac = (d.get("mac") or "").upper()
                if mac:
                    seen[mac] = (BAND.get(svc, str(svc)), box["host"], d.get("signal", "-"))

    devices = json.load(open(path))
    for d in devices.get("devices", []):
        mac = (d.get("mac") or "").upper()
        if d.get("radio") == "ble":
            d["band_24ghz"] = "2.4GHz(BLE)"  # invisible to TR-064, still a real 2.4GHz emitter
            continue
        if mac and mac in seen:
            band, box, sig = seen[mac]
            d["band_live"] = band; d["fb_box"] = box; d["signal_pct"] = sig
            d["band_24ghz"] = "2.4GHz" if band.startswith("2.4") else "5GHz"
            d["interference_suspect"] = band.startswith("2.4")
        else:
            d["band_live"] = "offline/away"
    json.dump(devices, open(path, "w"), indent=2, ensure_ascii=False)

    live24 = [d for d in devices["devices"] if d.get("band_live", "").startswith("2.4")]
    print(f"Synced {path}. Live 2.4GHz emitters right now: {[d['name'] for d in live24]}")

if __name__ == "__main__":
    main()
