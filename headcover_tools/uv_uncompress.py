"""Where a 3D view's surface curls away (the barrel's bottom edge), Photoshop's map squeezes many screen rows onto a few
layout rows, which smears the leather into streaks. There the map keeps a minimum rate instead, folding back at the
piece edge, so the leather stays leather. python uv_uncompress.py PROOF_DIR VIEW_NAME[,VIEW_NAME] [min_frac]"""
import json, sys, zlib, numpy as np
d=sys.argv[1]; names=set(sys.argv[2].split(',')); FR=float(sys.argv[3]) if len(sys.argv)>3 else 0.55
P=json.load(open(d+'/proof.json'))
for v in P['views']:
    if v['name'] not in names: continue
    x0,y0,w,h=v['bbox']; raw=np.frombuffer(zlib.decompress(open(d+'/'+v['uv'],'rb').read()),np.int16).astype(np.int32).reshape(h,w,2)&0xffff
    U=np.cumsum(raw[...,0],1)&0xffff; V=(np.cumsum(raw[...,1],1)&0xffff).astype(float); has=U!=65535; n=0
    for x in range(w):
        ys=np.where(has[:,x])[0]
        if len(ys)<40: continue
        col=V[ys,x]; dv=np.gradient(col); med=np.median(dv[len(dv)//4:3*len(dv)//4])
        if med<=0: continue
        # from the bottom up: the squeezed band
        k=len(col)-1
        while k>len(col)//2 and dv[k]<FR*med: k-=1
        if len(col)-1-k<3: continue
        vend=col[-1]; rate=FR*med
        for j,i in enumerate(range(k+1,len(col))):
            t=col[k]+rate*(j+1)
            if t>vend: t=2*vend-t        # fold back at the piece edge
            V[ys[i],x]=t; n+=1
    Vi=np.where(has,np.round(V),65535).astype(np.int32); inter=np.stack([U,Vi],-1); dd=inter.copy(); dd[:,1:]=inter[:,1:]-inter[:,:-1]
    open(d+'/'+v['uv'],'wb').write(zlib.compress(dd.astype(np.int16).tobytes(),9)); print(v['name'],'px',n)
