#!/usr/bin/env python3
"""Leeres-Haus-Rekorder (v2) — pro Sekunde pro Link ZWEI Metriken:
  raw = amp_var (aktuelle Metrik, gain-kompensiert)
  cm  = common-mode-bereinigte Varianz (jedes Paket durch seinen Subcarrier-Mittelwert
        geteilt -> killt AGC-Gain-Sprünge, wie beim Atem-Detektor)
Schreibt ~/still_record.jsonl. Zweck: echten Rausch-Boden im leeren Haus messen +
testen, ob cm den Boden deutlich senkt (dann lohnt der Firmware-Metrik-Fix).
Usage: python3 mesh_record2.py [sekunden]   (default 1500 = 25min)
"""
import socket, time, struct, collections, json, sys
import numpy as np
DUR = int(sys.argv[1]) if len(sys.argv)>1 else 1500
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP_SUFFIX = {"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
def metrics(amps):
    if len(amps)<2: return 0.0,0.0
    L=max(set(len(a) for a in amps),key=[len(a) for a in amps].count)
    A=np.array([a for a in amps if len(a)==L]); act=A.mean(0)>2.0
    if not act.any(): return 0.0,0.0
    Aa=A[:,act]
    raw=float(Aa.var(0).mean())
    m=Aa.mean(1,keepdims=True); m[m<1e-6]=1e-6
    cm=float((Aa/m).var(0).mean()*1e4)
    return raw,cm
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM)
s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(("0.0.0.0",5006)); s.settimeout(0.5)
out=open("still_record.jsonl","w")  # writes to CWD; run from wherever you want the output
win=collections.defaultdict(list); win_end=time.time()+1.0; t0=time.time()
print(f"Still-Rekorder auf :5006 -> ~/still_record.jsonl  ({DUR}s)", flush=True)
while time.time()-t0 < DUR:
    try: pkt,_=s.recvfrom(2048)
    except socket.timeout: pkt=None
    if pkt and len(pkt)>=23 and pkt[:4]==b"MESH":
        mm,pm=pkt[5:11],pkt[11:17]
        if mm[-2:].hex() in AP_SUFFIX or pm[-2:].hex() in AP_SUFFIX: continue
        g256,clen=struct.unpack_from("<HH",pkt,19)
        csi=np.frombuffer(pkt[23:23+clen],dtype=np.int8).astype(np.float32); n=len(csi)//2
        amp=(g256/256.0)*np.sqrt(csi[0:2*n:2]**2+csi[1:2*n:2]**2)
        win[(nm(mm),nm(pm))].append(amp)
    if time.time()>=win_end:
        rooms=list(NAMES.values()); raw={}; cm={}
        for i in range(len(rooms)):
            for j in range(i+1,len(rooms)):
                a,b=rooms[i],rooms[j]
                rs=[];cs=[]
                for d in ((a,b),(b,a)):
                    r,c=metrics(win[d])
                    if r>0: rs.append(r); cs.append(c)
                if rs: raw[f"{a}<->{b}"]=round(float(np.mean(rs)),2); cm[f"{a}<->{b}"]=round(float(np.mean(cs)),3)
        out.write(json.dumps({"t":round(time.time()-t0,1),"raw":raw,"cm":cm})+"\n"); out.flush()
        el=time.time()-t0
        if int(el)%30<1:
            print(f"t={el:6.1f}s  {len(raw)} links  raw_max={max(raw.values()) if raw else 0:.0f}  cm_max={max(cm.values()) if cm else 0:.2f}", flush=True)
        win=collections.defaultdict(list); win_end=time.time()+1.0
print("fertig.", flush=True)
