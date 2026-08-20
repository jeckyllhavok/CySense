#!/usr/bin/env python3
"""Praesenz-Baseline-Rekorder — loggt pro Link pro Fenster (bpm, conf, nvotes)
als JSONL. Nutzt exakt die resp_detect-Pipeline (CM-removal + 1/f-whiten +
band-consensus). Zweck: Leer-Boden pro Zonen-Link messen -> Praesenz-Schwelle.
Usage: python3 presence_record.py [dauer_s]  (default 900)
"""
import socket, time, struct, sys, collections, json
import numpy as np
DUR = int(sys.argv[1]) if len(sys.argv) > 1 else 900
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP = {"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
WIN=90.0; FS=10.0; BAND=(0.18,0.55); PROM=4.0
def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
def smooth(p,w): k=np.ones(w)/w; return np.convolve(p,k,mode="same")
def analyze(rows):
    t=np.array([r[0] for r in rows]); t=t-t[0]
    if t[-1]<20: return None
    Ls=[len(r[1]) for r in rows]; L=max(set(Ls),key=Ls.count)
    A=np.array([r[1] for r in rows if len(r[1])==L]); tt=np.array([r[0] for r in rows if len(r[1])==L]); tt-=tt[0]
    sel=np.where(A.mean(0)>3)[0]
    if len(sel)<8: return None
    A=A[:,sel]; cm=A.mean(1,keepdims=True); cm[cm<1e-6]=1e-6; A=A/cm
    grid=np.arange(0,tt[-1],1/FS); freqs=np.fft.rfftfreq(len(grid),1/FS)
    band=(freqs>=BAND[0])&(freqs<=BAND[1]); win=np.hanning(len(grid)); votes=[]
    for j in range(A.shape[1]):
        x=np.interp(grid,tt,A[:,j]); x=x-x.mean()
        if x.std()<1e-9: continue
        x=x-np.polyval(np.polyfit(grid,x,1),grid)
        P=np.abs(np.fft.rfft(x*win))**2; Pw=P/(smooth(P,31)+1e-9); pb=Pw[band]
        if pb.max()>PROM: votes.append(freqs[band][pb.argmax()])
    if len(votes)<4: return (0,0.0,len(votes))
    bins=np.arange(BAND[0],BAND[1],0.017); h,_=np.histogram(votes,bins=bins)
    return (float((bins[h.argmax()]+0.0085)*60), 100.0*h.max()/len(votes), len(votes))
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
s.bind(("0.0.0.0",5006)); s.settimeout(0.3)
out=open("presence_base.jsonl","w")  # writes to CWD
buf=collections.defaultdict(lambda: collections.deque()); t0=time.time(); nxt=t0+95
print(f"Praesenz-Baseline :5006 -> ~/presence_base.jsonl  ({DUR}s)",flush=True)
while time.time()-t0<DUR:
    try: p,_=s.recvfrom(2048)
    except: p=None
    now=time.time()
    if p and len(p)>=23 and p[:4]==b"MESH":
        mm,pm=p[5:11],p[11:17]
        if mm[-2:].hex() not in AP and pm[-2:].hex() not in AP:
            g,cl=struct.unpack_from("<HH",p,19)
            csi=np.frombuffer(p[23:23+cl],dtype=np.int8).astype(np.float32); n=len(csi)//2
            amp=(g/256.0)*np.sqrt(csi[0:2*n:2]**2+csi[1:2*n:2]**2)
            buf[f"{nm(mm)}<-{nm(pm)}"].append((now,amp))
    for dq in buf.values():
        while dq and now-dq[0][0]>WIN: dq.popleft()
    if now>=nxt:
        nxt=now+5
        for link,dq in list(buf.items()):
            if len(dq)<200: continue
            r=analyze(list(dq))
            if not r: continue
            bpm,conf,nv=r
            out.write(json.dumps({"t":round(now-t0,1),"link":link,"bpm":round(bpm,1),"conf":round(conf,0),"nv":nv})+"\n"); out.flush()
        el=now-t0
        if int(el)%60<5: print(f"t={el:5.0f}s  {len(buf)} links",flush=True)
print("fertig.",flush=True)
