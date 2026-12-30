import numpy as np, json, sys
from PIL import Image
from scipy.ndimage import gaussian_filter as G, map_coordinates
from scipy.signal import fftconvolve
S='/tmp/claude-0/s/148086320097/scratchpad/'
im=np.array(Image.open(S+'ost/photo.png')).astype(float)
lap=np.median(im[250:300,760:1450].reshape(-1,3),0); lap2=np.median(im[340:365,500:2100].reshape(-1,3),0); print('laptop',lap,lap2)
# corners (tl,tr,br,bl) inside each swatch, photo px (crop offset 440,740)
C={'black':[(52,24),(484,36),(464,760),(26,762)],'light-brown':[(512,42),(930,48),(928,770),(488,778)],'brown':[(962,46),(1386,46),(1392,786),(956,786)],'tan':[(1420,46),(1836,52),(1846,786),(1418,776)]}
hole={'black':(262,72),'light-brown':(725,88),'brown':(1174,96),'tan':(1630,87)}
L=lap2*.65+lap2.mean()*.35; 
src={};sm={}
for k,c in C.items():
    c=np.array(c,float)+[440,740]; w=int(np.hypot(*(c[1]-c[0])));h=int(np.hypot(*(c[3]-c[0])))
    v,u=np.mgrid[0:h,0:w]; u=u/(w-1);v=v/(h-1)
    P=lambda i:c[0][i]*(1-u)*(1-v)+c[1][i]*u*(1-v)+c[2][i]*u*v+c[3][i]*(1-u)*v
    X,Y=P(0),P(1); a=np.stack([map_coordinates(im[...,i],[Y,X],order=1) for i in range(3)],-1)
    hx,hy=hole[k][0]+440,hole[k][1]+740; bad=np.hypot(X-hx,Y-hy)<34
    veil=L*.03; a=np.clip((a-veil)*(215/(L-veil)),0,255)
    if k=='black':
        bad|=(np.hypot((X-440-232)*.8+(Y-740-292)*-.6,((X-440-232)*.6+(Y-740-292)*.8)*.45)<30)   # one long scratch, not the leather's look
    med=np.median(a.reshape(-1,3),0); lum=a.mean(2)
    q=lambda z,s:G(z,s,mode='nearest')
    ch=q(a,(55,55,0))/q(lum,55)[...,None]; a*=(ch.mean((0,1))/ch)**(1. if k in('black','brown') else .85)     # same hue all over
    lo=q(a.mean(2),75); a*=((lo.mean()/lo)**(.92 if k in('black','brown') else .7))[...,None]
    tgt={'black':(34,34,37),'light-brown':(146,84,52),'brown':(86,64,50),'tan':(178,121,64)}[k]
    a*=np.array(tgt)/np.median(a.reshape(-1,3),0); a=np.clip(a,0,255)
    src[k]=a;sm[k]=bad; print(k,med.round(),a.shape,np.median(a.reshape(-1,3),0).round())
if __name__=='__main__':
    W,H=1536,1152; B,O=192,64; st=B-O
    for k in (sys.argv[1:] or C):
        rng=np.random.default_rng(7); a=src[k];bad=sm[k]
        A=[a,a[:,::-1]];Bd=[bad,bad[:,::-1]]
        out=np.zeros((H,W,3));kn=np.zeros((H,W))
        valid=[fftconvolve(b.astype(float),np.ones((B,B)),'valid')<.5 for b in Bd]; use=[np.zeros(v.shape) for v in valid]
        F=[x/ x.std() for x in A]; sd=a.std()
        for y in range(0,H,st):
            for x in range(0,W,st):
                yy=(np.arange(B)+y)%H;xx=(np.arange(B)+x)%W;ix=np.ix_(yy,xx)
                t=out[ix]/sd;m=kn[ix]
                best=[]
                for f in (0,1):
                    e=np.zeros(valid[f].shape)
                    if m.any():
                        for c in range(3):
                            e+=fftconvolve(F[f][...,c]**2,m[::-1,::-1],'valid')-2*fftconvolve(F[f][...,c],(m*t[...,c])[::-1,::-1],'valid')+(m*t[...,c]**2).sum()
                        e/=m.sum()
                    e=e+use[f]*.35; e[~valid[f]]=1e9; best.append(e)
                E_=np.concatenate([b.ravel() for b in best]); mn=E_.min(); cand=np.flatnonzero(E_<=mn*1.08+.01) if m.any() else np.flatnonzero(E_<1e8)
                i=rng.choice(cand); n0=best[0].size; f=int(i>=n0); py,px=np.unravel_index(i-(n0 if f else 0),best[f].shape)
                p=A[f][py:py+B,px:px+B]
                qy,qx=np.mgrid[0:use[f].shape[0],0:use[f].shape[1]]; use[f]+=np.exp(-((qy-py)**2+(qx-px)**2)/(2*45**2))
                w2=use[1-f]; qx2=w2.shape[1]-1-px; w2+=np.exp(-((qy-py)**2+(qx-qx2)**2)/(2*45**2))
                err=((p-out[ix])**2).sum(2); err=G(err,1)+1
                def seam(e):   # e: B x O, cost; returns cut per row
                    D=e.copy()
                    for r in range(1,B):
                        q=np.pad(D[r-1],1,constant_values=1e18); D[r]+=np.minimum(np.minimum(q[:-2],q[1:-1]),q[2:])
                    j=D[-1].argmin();cut=[j]
                    for r in range(B-2,-1,-1):
                        a0=max(j-1,0);j=a0+D[r,a0:j+2].argmin();cut.append(j)
                    return np.array(cut[::-1])
                al=np.ones((B,B)); cols=np.arange(O)[None]
                if m[B//2,O//2]>0 : al[:,:O]*=cols>=seam(err[:,:O])[:,None]
                if m[O//2,B//2]>0 : al[:O]*=(cols>=seam(err[:O].T)[:,None]).T
                if m[B//2,-O//2]>0: al[:,-O:]*=(cols>=seam(err[:,::-1][:,:O])[:,None])[:,::-1]
                if m[-O//2,B//2]>0: al[-O:]*=((cols>=seam(err[::-1][:O].T)[:,None]).T)[::-1]
                al=G(al,1.4,mode='nearest'); al=np.where(m>0,al,1)[...,None]
                out[ix]=out[ix]*(1-al)+p*al; kn[ix]=1
        np.save(S+f'ost/{k}.npy',out.astype(np.float32)); Image.fromarray(np.clip(out,0,255).astype(np.uint8)).save(S+f'ost/{k}.png')
