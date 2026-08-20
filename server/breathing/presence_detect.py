#!/usr/bin/env python3
"""Praesenz-Detektor — binaeres "stille Person anwesend?" pro Zone.
Nutzt die resp_detect-Analyse (CM+whiten+band-consensus) pro Zonen-Link, aber die
Entscheidung ist RATEN-KONZENTRATION (gegen Leer-Boden kalibriert 2026-08-10):
LEER = Peaks verstreut (std ~5/min), BELEGT = Rate konzentriert (std ~2/min).
Regel: ueber W=40 Fenster, >=16 starke Peaks (conf>=40), std<3.0/min, Rate persistent.
Usage: python3 presence_detect.py
"""
import socket, time, struct, collections, json
import numpy as np
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP={"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
WIN=90.0; FS=10.0; BAND=(0.18,0.55); PROM=4.0
# kalibrierte Praesenz-Parameter (0% Fehlalarm auf Leer-Baseline)
W=40; CONF=40; MINSTRONG=16; STDMAX=3.0; PERS=3.0
# EDIT ME: which links cross each still-zone you want monitored — export this
# straight from tools/bistatic_planner.html's "coverage" result, translated to
# rx<-tx mac-suffix link keys (see the NAMES dict above for your own mapping).
ZONES={"Bed":["aabb<-8899","aabb<-0011"], "Kids bed":["6677<-0011","6677<-8899"], "Sofa":["eeff<-8899","eeff<-0011"]}
def nm(m): return NAMES.get(m[-2:].hex(),m[-2:].hex())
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
    if len(votes)<4: return (0,0.0)
    bins=np.arange(BAND[0],BAND[1],0.017); h,_=np.histogram(votes,bins=bins)
    return (float((bins[h.argmax()]+0.0085)*60), 100.0*h.max()/len(votes))
def link_present(hist):   # hist: deque of (bpm,conf) -> (present, rate)
    strong=[b for b,c in hist if c>=CONF]
    if len(strong)<MINSTRONG: return (False,0)
    sd=np.std(strong); half=len(strong)//2
    m1=np.median(strong[:half]); m2=np.median(strong[half:])
    if sd<STDMAX and abs(m1-m2)<PERS: return (True,float(np.median(strong)))
    return (False,0)
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
s.bind(("0.0.0.0",5006)); s.settimeout(0.3)
buf=collections.defaultdict(lambda: collections.deque())
hist=collections.defaultdict(lambda: collections.deque(maxlen=W))
last=time.time()+95
allz=[l for ls in ZONES.values() for l in ls]
print(f"Praesenz-Detektor :5006  (W={W}, std<{STDMAX}, kalibriert 0% Fehlalarm)  ~{95+W*5}s bis erste Meldung",flush=True)
while True:
    try: p,_=s.recvfrom(2048)
    except: p=None
    now=time.time()
    if p and len(p)>=23 and p[:4]==b"MESH":
        mm,pm=p[5:11],p[11:17]
        if mm[-2:].hex() not in AP and pm[-2:].hex() not in AP:
            lk=f"{nm(mm)}<-{nm(pm)}"
            if lk in allz:
                g,cl=struct.unpack_from("<HH",p,19)
                csi=np.frombuffer(p[23:23+cl],dtype=np.int8).astype(np.float32); n=len(csi)//2
                amp=(g/256.0)*np.sqrt(csi[0:2*n:2]**2+csi[1:2*n:2]**2)
                buf[lk].append((now,amp))
    for dq in buf.values():
        while dq and now-dq[0][0]>WIN: dq.popleft()
    if now>=last:
        last=now+5
        for lk in allz:
            dq=buf.get(lk)
            if dq and len(dq)>=200:
                r=analyze(list(dq))
                if r: hist[lk].append(r)
        print(f"── {time.strftime('%H:%M:%S')} ──",flush=True)
        for zone,links in ZONES.items():
            best=(False,0,"")
            for lk in links:
                pr,rate=link_present(hist[lk])
                if pr and (not best[0] or rate): best=(True,rate,lk)
            if best[0]:
                print(f"  🟢 {zone:<10} PERSON DA  (~{best[1]:.0f}/min, {best[2]})",flush=True)
            else:
                fill=max(len(hist[l]) for l in links)
                print(f"  ⚪ {zone:<10} leer" + (f"  (sammle {fill}/{W})" if fill<W else ""),flush=True)
