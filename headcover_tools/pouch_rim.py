"""Valuables pouch top view: the rims were clamped to the panel's edge row (streaks). Each rim now shows the top band
of its own panel, at the same scale as the rest of the view. python pouch_rim.py PROOF_DIR"""
import json, sys, zlib, numpy as np
d=sys.argv[1]; P=json.load(open(d+'/proof.json')); RATE=7.0
plan={'ValuablesPouchMasterLayout copy 8': (5700, -1), 'ValuablesPouchMasterLayout copy 9': (200, +1)}
for v in P['views']:
    if v['name'] not in plan: continue
    edge, sgn = plan[v['name']]
    x0,y0,w,h=v['bbox']; raw=np.frombuffer(zlib.decompress(open(d+'/'+v['uv'],'rb').read()),np.int16).astype(np.int32).reshape(h,w,2)&0xffff
    U=np.cumsum(raw[...,0],1)&0xffff; V=(np.cumsum(raw[...,1],1)&0xffff).astype(np.int64); n=0
    for x in range(w):
        ys=np.where((V[:,x]==edge)&(U[:,x]!=65535))[0]
        if len(ys)<4: continue
        # the run's end that sits against the lining is where the leather folds over: that row is the edge itself
        anchor=ys.max() if sgn<0 else ys.min()
        for y in ys:
            V[y,x]=edge+sgn*abs(anchor-y)*RATE; n+=1
    inter=np.stack([U,V.astype(np.int32)],-1); dd=inter.copy(); dd[:,1:]=inter[:,1:]-inter[:,:-1]
    open(d+'/'+v['uv'],'wb').write(zlib.compress(dd.astype(np.int16).tobytes(),9)); print(v['name'],'rim px',n)
