#!/usr/bin/env python3
"""Spektren-Rekorder fuers leere Haus — loggt pro Link das ROHE Atem-Band-Spektrum
S_k(f) (CM-bereinigt + 1/f-gewhitent, gleiche Verarbeitung wie breath_tomo), alle
~8s. Daraus -> Leer-Atem-Boden B_k(f) = Median ueber Zeit, den der Tomograph abzieht
(entfernt stationaere Geraete-/Geometrie-Artefakte im Atem-Band).
Usage: python3 mesh_spec_record.py [sekunden]   (default 1500)
"""
import socket, time, struct, collections, json, sys
import numpy as np
DUR=int(sys.argv[1]) if len(sys.argv)>1 else 1500
# EDIT ME: map each node's MAC-suffix (last 2 bytes, from the firmware
# boot log or `esptool.py read_mac`) to a room/zone name of your own.
NAMES = {"aabb":"bedroom","ccdd":"hallway","eeff":"living","0011":"kitchen",
         "2233":"bathroom","4455":"office","6677":"kids","8899":"living2"}
AP={"a0b0","c0d0"}  # EDIT ME: your router(s)' MAC suffixes
WIN=75.0; FS=10.0; BAND=(0.15,0.55)
NG=int(WIN*FS); FREQS=np.fft.rfftfreq(NG,1/FS); BANDM=(FREQS>=BAND[0])&(FREQS<=BAND[1]); NB=int(BANDM.sum()); HAN=np.hanning(NG)
ROOMS=list(NAMES.values()); LINKS=[(ROOMS[i],ROOMS[j]) for i in range(len(ROOMS)) for j in range(i+1,len(ROOMS))]
def nm(m): return NAMES.get(m[-2:].hex(), m[-2:].hex())
def smooth(p,w): k=np.ones(w)/w; return np.convolve(p,k,mode="same")
def spectrum(rows,t_now):
    if len(rows)<40: return None
    Ls=[len(r[1]) for r in rows]; L=max(set(Ls),key=Ls.count)
    tt=np.array([r[0] for r in rows if len(r[1])==L]); A=np.array([r[1] for r in rows if len(r[1])==L])
    if len(tt)<40 or tt[-1]-tt[0]<40: return None
    sel=np.where(A.mean(0)>3)[0]
    if len(sel)<8: return None
    A=A[:,sel]; cm=A.mean(1,keepdims=True); cm[cm<1e-6]=1e-6; A=A/cm
    grid=t_now-WIN+np.arange(NG)/FS; S=np.zeros(NB)
    for j in range(A.shape[1]):
        x=np.interp(grid,tt,A[:,j],left=A[0,j],right=A[-1,j]); x=x-x.mean()
        if x.std()<1e-9: continue
        x=x-np.polyval(np.polyfit(grid-grid[0],x,1),grid-grid[0])
        Pw=np.abs(np.fft.rfft(x*HAN))**2; Pw=Pw/(smooth(Pw,31)+1e-9); S+=Pw[BANDM]
    return S
s=socket.socket(socket.AF_INET,socket.SOCK_DGRAM); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
s.bind(("0.0.0.0",5006)); s.settimeout(0.5)
out=open("breath_spec.jsonl","w")  # writes to CWD
buf=collections.defaultdict(lambda: collections.deque()); t0=time.time(); nxt=t0+80  # erst nach Fenster-Aufbau
print(f"Spektren-Rekorder :5006 -> ~/breath_spec.jsonl  ({DUR}s, {NB} Freq-Bins)",flush=True)
while time.time()-t0<DUR:
    try: pkt,_=s.recvfrom(2048)
    except socket.timeout: pkt=None
    now=time.time()
    if pkt and len(pkt)>=23 and pkt[:4]==b"MESH":
        mm,pm=pkt[5:11],pkt[11:17]
        if mm[-2:].hex() not in AP and pm[-2:].hex() not in AP:
            g256,clen=struct.unpack_from("<HH",pkt,19)
            csi=np.frombuffer(pkt[23:23+clen],dtype=np.int8).astype(np.float32); n=len(csi)//2
            amp=(g256/256.0)*np.sqrt(csi[0:2*n:2]**2+csi[1:2*n:2]**2)
            buf[tuple(sorted((nm(mm),nm(pm))))].append((now,amp))
    for dq in buf.values():
        while dq and now-dq[0][0]>WIN: dq.popleft()
    if now>=nxt:
        nxt=now+8; spec={}
        for a,b in LINKS:
            S=spectrum(buf.get((a,b)) or collections.deque(),now)
            if S is not None: spec[f"{a}<->{b}"]=[round(float(v),3) for v in S]
        if spec:
            out.write(json.dumps({"t":round(now-t0,1),"spec":spec})+"\n"); out.flush()
            if int(now-t0)%40<8: print(f"t={now-t0:6.0f}s  {len(spec)} Links geloggt",flush=True)
print("fertig.",flush=True)
