#!/usr/bin/env python3
import socket, struct, collections, numpy as np, time
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP={"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
watch={"aabb<->6677","aabb<->0011","6677<->8899","eeff<->4455"}  # EDIT ME: links to watch
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
s.bind(("0.0.0.0",5006)); s.settimeout(0.3)
D=collections.defaultdict(lambda:{"g":[],"r":[],"amp":[],"cm":[]})
t=time.time()
while time.time()-t<7:
    try: p,_=s.recvfrom(2048)
    except: continue
    if p[:4]!=b"MESH" or len(p)<23: continue
    a,b=nm(p[5:11]),nm(p[11:17])
    if a in AP or b in AP: continue
    lk="<->".join(sorted([a,b]))
    if lk not in watch: continue
    rssi=struct.unpack_from("b",p,17)[0]; g256,clen=struct.unpack_from("<HH",p,19)
    csi=np.frombuffer(p[23:23+clen],dtype=np.int8).astype(np.float32); n=len(csi)//2
    raw_amp=np.sqrt(csi[0:2*n:2]**2+csi[1:2*n:2]**2)          # OHNE gain-comp
    amp=(g256/256.0)*raw_amp                                   # MIT gain-comp
    d=D[lk]; d["g"].append(g256); d["r"].append(rssi); d["amp"].append(float(amp.mean()))
hdr="%-16s%6s%6s%12s%10s%14s%9s" % ("LINK","pkts","RSSI","gain_uniq","gain_std","wechsel/frame","amp_CV")
print(hdr)
for lk in sorted(watch):
    d=D[lk]; g=np.array(d["g"]); r=np.array(d["r"]); amp=np.array(d["amp"])
    if len(g)<5:
        print("%-16s  (zu wenig pakete)"%lk); continue
    switches=float(np.mean(np.diff(g)!=0))
    print("%-16s%6d%6.0f%12d%10.0f%14.2f%9.2f" % (lk,len(g),r.mean(),len(set(g)),g.std(),switches,amp.std()/max(amp.mean(),1)))
print("\ngain_uniq=Anzahl versch. Gain-Werte, wechsel/frame=Anteil Frames mit Gain-Sprung, amp_CV=Streuung/Mittel (Rauschmaß)")
