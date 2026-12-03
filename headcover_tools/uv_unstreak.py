"""Where a 3D view's UV map was clamped at a piece edge (the same layout row repeated down a column, which smears
the leather into streaks), fold the map back on itself instead, so the texture mirrors rather than stretches.
python uv_unstreak.py PROOF_DIR [min_run]"""
import json, sys, zlib, numpy as np
d=sys.argv[1]; MIN=int(sys.argv[2]) if len(sys.argv)>2 else 4
P=json.load(open(d+'/proof.json'))
for v in P['views']:
    x0,y0,w,h=v['bbox']; raw=np.frombuffer(zlib.decompress(open(d+'/'+v['uv'],'rb').read()),np.int16).astype(np.int32).reshape(h,w,2)&0xffff
    U=np.cumsum(raw[...,0],1)&0xffff; V=np.cumsum(raw[...,1],1)&0xffff; has=U!=65535; fixed=0
    for axis_rev in (False,True):          # runs at the bottom of each column, then at the top
        for x in range(w):
            ys=np.where(has[:,x])[0]
            if len(ys)<3*MIN: continue
            seq=ys[::-1] if not axis_rev else ys
            r=1
            while r<len(seq) and V[seq[r],x]==V[seq[0],x] and U[seq[r],x]==U[seq[0],x] or (r<len(seq) and V[seq[r],x]==V[seq[0],x] and abs(int(U[seq[r],x])-int(U[seq[0],x]))<=1): r+=1
            if r<MIN or 2*r>=len(seq): continue
            run=seq[:r][::-1]; above=seq[r:2*r]      # run ordered from its inner end outward; mirror the rows before it
            U[run,x]=U[above,x]; V[run,x]=V[above,x]; fixed+=r
    inter=np.stack([U,V],-1); dd=inter.copy(); dd[:,1:]=inter[:,1:]-inter[:,:-1]
    open(d+'/'+v['uv'],'wb').write(zlib.compress(dd.astype(np.int16).tobytes(),9))
    print(v['name'],'px unstreaked',fixed)
