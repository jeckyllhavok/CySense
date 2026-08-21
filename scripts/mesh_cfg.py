#!/usr/bin/env python3
"""Config-over-air for the mesh nodes (UDP :5008). Run on the server or a laptop
on the same LAN. Lets you re-assign TX/RX roles, retune the beacon rate, and push
OTA firmware without re-flashing — the building block for an automated geometry
sweep (iterate TX sets, measure each back-to-back, keep the best).

  ./mesh_cfg.py ping [ip]                 # ip -> unicast (reliable); no ip -> broadcast
                                          #   Many APs (e.g. FritzBox) don't forward a
                                          #   subnet broadcast to WiFi clients, so prefer
                                          #   a unicast ip. The server already knows every
                                          #   node's ip from the source of its CSI stream.
  ./mesh_cfg.py role  <ip> tx|rx|auto     # set role (node reboots)
  ./mesh_cfg.py hz    <ip> 33             # set beacon rate (node reboots)
  ./mesh_cfg.py ota   <ip> http://<server>:8000/mesh_node.bin
  ./mesh_cfg.py reboot <ip>

<ip> = a node's IP, or 'bcast' for a broadcast to all (ping/role/hz/reboot).
Find node IPs quickly with 'ping' — every node answers with mac/role/hz/version.
Set BCAST below to your LAN's broadcast address.
"""
import socket, sys, time

PORT = 5008
BCAST = "192.168.1.255"   # EDIT ME: your LAN broadcast address

def send(ip, msg, wait=1.5):
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
    s.settimeout(0.4)
    dst = BCAST if ip == "bcast" else ip
    s.sendto(msg.encode(), (dst, PORT))
    t0 = time.time()
    while time.time() - t0 < wait:
        try:
            data, addr = s.recvfrom(256)
            print(f"  {addr[0]:<15} {data.decode(errors='replace')}")
        except socket.timeout:
            pass
    s.close()

def main():
    a = sys.argv[1:]
    if not a:
        print(__doc__); return
    cmd = a[0]
    if cmd == "ping":
        tgt = a[1] if len(a) > 1 else "bcast"
        print(f"PING -> {tgt}:")
        send(tgt, "PING", wait=2.0)
    elif cmd == "role" and len(a) == 3:
        send(a[1], f"ROLE {a[2]}")
    elif cmd == "hz" and len(a) == 3:
        send(a[1], f"HZ {a[2]}")
    elif cmd == "ota" and len(a) == 3:
        send(a[1], f"OTA {a[2]}", wait=30.0)   # wait longer: OTA is running
    elif cmd == "reboot" and len(a) == 2:
        send(a[1], "REBOOT")
    else:
        print(__doc__)

if __name__ == "__main__":
    main()
