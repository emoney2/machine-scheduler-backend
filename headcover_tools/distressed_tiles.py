# Distressed tiles: quilted from photos of Justin's real swatches (3 x 5 in, 150 px/in)
import numpy as np, json, sys, io
from PIL import Image,ImageCms,ImageOps
from scipy.ndimage import gaussian_filter as G, map_coordinates, percentile_filter
from scipy.signal import fftconvolve
from multiprocessing import Pool
O_='/tmp/claude-0/s/148086320097/scratchpad/dis/'
im0=Image.open('/mnt/user-data/attachments/4af7b964-dec8-545f-8f81-461e0421fe44/0d919194-image.jpg')
p=ImageCms.ImageCmsProfile(io.BytesIO(im0.info['icc_profile']))
im0=ImageOps.exif_transpose(im0); im0=ImageCms.profileToProfile(im0,p,ImageCms.createProfile('sRGB'),outputMode='RGB')
im=np.array(im0).astype(float); f=im.shape[1]/1500
C={'dark-brown':[(88,154),(601,205),(596,487),(82,453)],'chestnut':[(78,470),(595,505),(590,791),(73,766)],'brown':[(92,800),(604,832),(598,1105),(80,1095)],'sand':[(67,1135),(577,1160),(560,1439),(49,1429)],
'black':[(90,1468),(596,1454),(594,1727),(88,1751)],'forest-green':[(617,253),(1073,298),(1070,559),(616,540)],'charcoal':[(620,561),(1075,582),(1072,841),(622,839)],'slate-grey':[(638,859),(1087,866),(1080,1125),(638,1127)],
'navy-blue':[(612,1147),(1057,1143),(1057,1405),(612,1423)],'olive':[(619,1451),(1075,1461),(1057,1717),(614,1721)]}
hole={'dark-brown':(571,342),'chestnut':(565,650),'brown':(572,969),'sand':(542,1297),'black':(566,1595),'forest-green':(1048,430),'charcoal':(1048,715),'slate-grey':(1060,995),'navy-blue':(1036,1273),'olive':(1043,1588)}
lap=np.median(im[int(400*f):int(600*f),int(1220*f):int(1460*f)].reshape(-1,3),0)
def source(k):
    c=np.array(C[k],float)*f; w,h=742,440
    v,u=np.mgrid[0:h,0:w]; u=u/(w-1);v=v/(h-1)
    P=lambda i:c[0][i]*(1-u)*(1-v)+c[1][i]*u*(1-v)+c[2][i]*u*v+c[3][i]*(1-u)*v
    X,Y=P(0),P(1); a=np.stack([map_coordinates(im[...,i],[Y,X],order=1) for i in range(3)],-1)
    bad=np.hypot(X-hole[k][0]*f,Y-hole[k][1]*f)<24
    L=lap*.65+lap.mean()*.35; veil=L*.03; a=np.clip((a-veil)*(215/(L-veil)),0,255)
    raw=np.median(a.reshape(-1,3),0),a.mean((0,1))
    q=lambda z,s:G(z,s,mode='nearest')
    lum=lambda z:z.mean(2)   # even out the light, keep the hide's own marks and mottling
    s,e={'black':(60,.85),'dark-brown':(28,.95),'charcoal':(70,.8),'chestnut':(110,.6),'olive':(120,.55),'navy-blue':(110,.6)}.get(k,(100,.65))
    ch=q(a,(90,90,0))/q(lum(a),90)[...,None]; a*=(ch.mean((0,1))/ch)**.8
    lo=q(lum(a),s); a*=((np.median(lo)/lo)**e)[...,None]
    a=np.clip(a,0,255)
    return np.clip(a,0,255),bad,raw
W,H=1584,1152; B,O=224,80; st=B-O
def seam(e):
    D=e.copy()
    for r in range(1,B):
        q=np.pad(D[r-1],1,constant_values=1e18); D[r]+=np.minimum(np.minimum(q[:-2],q[1:-1]),q[2:])
    j=D[-1].argmin();cut=[j]
    for r in range(B-2,-1,-1):
        a0=max(j-1,0);j=a0+D[r,a0:j+2].argmin();cut.append(j)
    return np.array(cut[::-1])
def quilt(k):
    global W,H,B,O,st
    big=True; W,H,B,O=(1536,1152,288,96) if big else (1584,1152,224,80); st=B-O
    a,bad,raw=source(k); rng=np.random.default_rng({'chestnut':14}.get(k,5))
    fl=[lambda z:z,lambda z:z[:,::-1],lambda z:z[::-1],lambda z:z[::-1,::-1]]
    A=[x(a) for x in fl]; ok=[fftconvolve(x(bad).astype(float),np.ones((B,B)),'valid')<.5 for x in fl]
    sd=a.std(); F=[x/sd for x in A]; use=np.zeros(ok[0].shape); vh,vw=use.shape
    out=np.zeros((H,W,3));kn=np.zeros((H,W))
    for y in range(0,H,st):
        for x in range(0,W,st):
            ix=np.ix_((np.arange(B)+y)%H,(np.arange(B)+x)%W); t=out[ix]/sd;m=kn[ix]; best=[]
            for n in range(4):
                e=np.zeros((vh,vw))
                if m.any():
                    for c in range(3):
                        e+=fftconvolve(F[n][...,c]**2,m[::-1,::-1],'valid')-2*fftconvolve(F[n][...,c],(m*t[...,c])[::-1,::-1],'valid')+(m*t[...,c]**2).sum()
                    e/=m.sum()
                e=e+fl[n](use)*(1.1 if k=='chestnut' else .7); e=np.where(ok[n],e,1e9)+(1e8 if (k=='chestnut' and n in(1,3)) else 0); best.append(e)
            E=np.stack(best); cand=np.flatnonzero(E<=E.min()*1.06+.01) if m.any() else np.flatnonzero(E<1e8)
            n,py,px=np.unravel_index(rng.choice(cand),E.shape); P=A[n][py:py+B,px:px+B]
            qy,qx=np.mgrid[0:vh,0:vw]; use+=fl[n](np.exp(-((qy-py)**2+(qx-px)**2)/(2*(B*.23)**2)))
            err=G(((P-out[ix])**2).sum(2),1)+1; al=np.ones((B,B)); cols=np.arange(O)[None]
            if m[B//2,O//2]>0 : al[:,:O]*=cols>=seam(err[:,:O])[:,None]
            if m[O//2,B//2]>0 : al[:O]*=(cols>=seam(err[:O].T)[:,None]).T
            if m[B//2,-O//2]>0: al[:,-O:]*=(cols>=seam(err[:,::-1][:,:O])[:,None])[:,::-1]
            if m[-O//2,B//2]>0: al[-O:]*=((cols>=seam(err[::-1][:O].T)[:,None]).T)[::-1]
            al=G(al,2,mode='nearest'); al=np.where(m>0,al,1)[...,None]
            out[ix]=out[ix]*(1-al)+P*al; kn[ix]=1
    Image.fromarray(np.clip(out,0,255).astype(np.uint8)).save(O_+k+'.png'); Image.fromarray(a.astype(np.uint8)).save(O_+k+'_src.png')
    return k,raw[1].round(),out.mean((0,1)).round(),np.median(out.reshape(-1,3),0).round()
if __name__=='__main__':
    print(im.shape,'laptop',lap); im0.save(O_+'photo.png')
    with Pool(4) as pl:
        for r in pl.imap(quilt,sys.argv[1:] or C): print(*r)
