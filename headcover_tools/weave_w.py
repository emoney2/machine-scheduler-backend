# Weave tiles from Justin's swatches: find the weave's own grid, straighten it, then build a big tile from whole squares.
import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter as G, map_coordinates
from weave_a import R,S
peaks={ # (integer index in A,B) : measured frequency
'black':([(-1,1),(-1,2),(-2,1),(2,0),(-2,2)],[(-.0083,.0117),(-.0083,.0239),(-.0166,.0122),(.0166,0),(-.0166,.0239)]),
'brown':([(0,1),(1,1),(-1,1),(2,1),(-2,1),(-1,2)],[(-.0002,.0088),(.0112,.0098),(-.0122,.0073),(.0234,.0103),(-.0244,.0068),(-.0127,.0161)]),
'cognac':([(1,1),(1,2),(2,1),(-1,0),(-2,1)],[(.0132,.0059),(.0151,.0137),(.0249,.0029),(-.0112,.0029),(-.0215,.0137)])}
Q=150/210
for k,(a,bad) in R.items():
    M,P=[np.array(z,float) for z in peaks[k]]; g=np.linalg.lstsq(M,P,rcond=None)[0]   # rows gA,gB
    h,w=bad.shape; y,x=np.mgrid[0:h,0:w].astype(float)
    l=a.mean(2);l=l-G(l,50);l[bad]=0;l/=G(l*l,50)**.5
    for sg in (90,55):
        th=None
        for it in range(4):
            if th is None: tA=g[0,0]*x+g[0,1]*y; tB=g[1,0]*x+g[1,1]*y; th=(tA,tB)
            r=[];wt=[]
            for m in M:
                ph=2*np.pi*(m[0]*th[0]+m[1]*th[1]); z=l*np.exp(-1j*ph); z=G(z.real,sg)+1j*G(z.imag,sg)
                q=np.angle(z*np.conj(z.mean())/abs(z.mean())); r.append(q/(2*np.pi)); wt.append(abs(z.mean()))
            Wt=np.array(wt)[:,None]; r=np.stack(r).reshape(len(M),-1)
            d=np.linalg.lstsq(M*Wt,r*Wt,rcond=None)[0].reshape(2,h,w); th=(th[0]+d[0],th[1]+d[1])
        if sg==90: g=np.array([[np.gradient(t,axis=1).mean(),np.gradient(t,axis=0).mean()] for t in th])
    print(k,'periods px',1/np.hypot(*g[0]),1/np.hypot(*g[1]),'resid',np.round(np.abs(d).max(),3),'coh',np.round(wt,2))
    pA,pB=int(round(Q/np.hypot(*g[0]))),int(round(Q/np.hypot(*g[1])))
    # straightened swatch: solve theta(x)=target
    t0A,t0B=np.ceil(th[0].min()),np.ceil(th[1].min()); nA=int(th[0].max()-t0A)+1;nB=int(th[1].max()-t0B)+1
    Y,X=np.mgrid[0:nB*pB,0:nA*pA].astype(float); tA=t0A+X/pA;tB=t0B+Y/pB; gi=np.linalg.inv(g)
    cx=gi[0,0]*tA+gi[0,1]*tB;cy=gi[1,0]*tA+gi[1,1]*tB
    for it in range(12):
        ea=tA-map_coordinates(th[0],[cy,cx],order=1,mode='nearest')-0; eb=tB-map_coordinates(th[1],[cy,cx],order=1,mode='nearest')
        oob=(cx<0)|(cx>w-1)|(cy<0)|(cy>h-1)
        # outside the swatch continue linearly
        ea=np.where(oob,0,ea);eb=np.where(oob,0,eb); cx+=gi[0,0]*ea+gi[0,1]*eb;cy+=gi[1,0]*ea+gi[1,1]*eb
    ok=(cx>4)&(cx<w-5)&(cy>4)&(cy<h-5)&~(map_coordinates(bad.astype(float),[cy,cx],order=1,mode='nearest')>0)
    al=np.stack([G(a[...,i],.45) for i in range(3)],-1); r=np.stack([map_coordinates(al[...,i],[cy,cx],order=3,mode='nearest') for i in range(3)],-1)
    # even light and hue (normalised blur inside the swatch)
    nb=lambda z,s:G(z*ok,s)/np.maximum(G(ok.astype(float),s),1e-3)
    L=r.mean(2); ch=np.stack([nb(r[...,i],45) for i in range(3)],-1)/nb(L,45)[...,None]; mc=ch[ok].mean(0); r*=(mc/ch)**(1 if k!='cognac' else .8)
    lo=nb(r.mean(2),50); r*=((np.median(lo[ok])/lo)**(.9 if k!='cognac' else .75))[...,None]; r=np.clip(r,0,255)
    Image.fromarray((r*ok[...,None]).astype(np.uint8)).save(S+k+'_flat.png')
    # quilt on the grid
    sA,sB=max(1,round(130/pA)),max(1,round(130/pB)); oA=max(1,round(60/pA))*pA;oB=max(1,round(60/pB))*pB
    stx,sty=sA*pA,sB*pB; bw,bh=stx+oA,sty+oB; W=stx*round(1500/stx);H=sty*round(1140/sty)
    out=np.zeros((H,W,3));kn=np.zeros((H,W));rng=np.random.default_rng(3); off=[(py,px) for py in range(0,r.shape[0]-bh+1,pB) for px in range(0,r.shape[1]-bw+1,pA) if ok[py:py+bh,px:px+bw].mean()>.997]
    use=dict.fromkeys(off,0.); sd=r[ok].std(); print('  patch',bw,bh,'tile',W,H,'choices',len(off))
    def seam(e):
        D=e.copy();n=len(D)
        for i in range(1,n):
            q=np.pad(D[i-1],1,constant_values=1e18);D[i]+=np.minimum(np.minimum(q[:-2],q[1:-1]),q[2:])
        j=D[-1].argmin();c=[j]
        for i in range(n-2,-1,-1):
            a0=max(j-1,0);j=a0+D[i,a0:j+2].argmin();c.append(j)
        return np.array(c[::-1])[:,None]
    for y0 in range(0,H,sty):
        for x0 in range(0,W,stx):
            ix=np.ix_((np.arange(bh)+y0)%H,(np.arange(bw)+x0)%W); t=out[ix];m=kn[ix]
            e=np.array([(((r[p:p+bh,q_:q_+bw]-t)**2).sum(2)*m).sum()/max(m.sum(),1)/sd**2+use[(p,q_)]*.5 for p,q_ in off])
            c=off[rng.choice(np.flatnonzero(e<=e.min()*1.05+1e-6))]
            for o in off: use[o]+=np.exp(-((o[0]-c[0])**2+(o[1]-c[1])**2)/(2*60**2))
            p=r[c[0]:c[0]+bh,c[1]:c[1]+bw]; er=G(((p-t)**2).sum(2),1)+1; al=np.ones((bh,bw)); cA=np.arange(oA)[None];cB=np.arange(oB)[None]
            if m[bh//2,oA//2]: al[:,:oA]*=cA>=seam(er[:,:oA])
            if m[oB//2,bw//2]: al[:oB]*=(cB>=seam(er[:oB].T)).T
            if m[bh//2,-oA//2]: al[:,-oA:]*=(cA>=seam(er[:,::-1][:,:oA]))[:,::-1]
            if m[-oB//2,bw//2]: al[-oB:]*=(cB>=seam(er[::-1][:oB].T)).T[::-1]
            al=np.where(m>0,G(al,1.5,mode='nearest'),1)[...,None]; out[ix]=t*(1-al)+p*al;kn[ix]=1
    Image.fromarray(np.clip(out,0,255).astype(np.uint8)).save(S+k+'.png'); print('  colour',out.mean((0,1)).round())
