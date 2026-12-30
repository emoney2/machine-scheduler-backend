# Split-tone gators ("2 Tone Deep Croco"): scale layout drawn from Justin's swatches (Dec 30): wide belly scales down the middle, rounded ones on the sides
import sys,json,numpy as np
from PIL import Image
from scipy.spatial import cKDTree
from scipy.ndimage import gaussian_filter
S='/tmp/claude-0/s/148086320097/scratchpad/'
PX=180; TW,TH=6.667,9.6; W,H=round(TW*PX),round(TH*PX); CX=.77*TW     # CX = where the middle of a cover falls
G=lambda a,s:gaussian_filter(a,s,mode='wrap'); C=lambda s:np.array([int(s[i:i+2],16) for i in (1,3,5)],float)
r=np.random.default_rng(21)
def noise(sy,sx=None): n=G(r.standard_normal((H,W)),(sy,sx or sy)); return n/n.std()
rel=lambda x:(x-CX+TW/2)%TW-TW/2
wav=lambda y:.10*np.sin(2*np.pi*y/TH+.6)+.05*np.sin(4*np.pi*y/TH+2)
# belly: 3 columns of wide scales; rows run across with a slight tilt
rows=16; rh=TH/rows; cw=.98; B=[]
jr=r.normal(0,.035,rows)
for c in (-1,0,1):
    for k in range(rows): B.append((CX+c*cw+wav((k+.5)*rh)+r.normal(0,.03),((k+.5)*rh+jr[k]+c*.07+r.normal(0,.03))%TH))
B=np.array(B); hb=1.5*cw
target=lambda ax:np.interp(ax,[hb,hb+.5,hb+1.2,TW/2],[.50,.40,.34,.32])      # scale size by distance from the middle
P=[]
for _ in range(60000):
    x,y=r.uniform(0,TW),r.uniform(0,TH); ax=abs(rel(x-wav(y)))
    if ax<hb+.17: continue
    s=target(ax)*.80
    if P:
        q=np.array(P); dx=np.abs(q[:,0]-x);dx=np.minimum(dx,TW-dx);dy=np.abs(q[:,1]-y);dy=np.minimum(dy,TH-dy)
        if (dx*dx+dy*dy).min()<s*s: continue
    P.append((x,y))
P=np.array(P)
tilew=lambda s:np.concatenate([s+[i*TW,j*TH] for i in(-1,0,1) for j in(-1,0,1)])
gy,gx=np.mgrid[0:TH:.03,0:TW:.03]; gp=np.c_[gx.ravel(),gy.ravel()]
for it in range(10):     # settle the small ones evenly, belly stays put
    A=np.concatenate([B,P]); _,i=cKDTree(tilew(A)).query(gp); off=np.array([[a*TW,b*TH] for a in(-1,0,1) for b in(-1,0,1)])[i//len(A)]; i=i%len(A)
    ww=1/target(np.abs(rel(gp[:,0]-wav(gp[:,1]))))**2; n=np.bincount(i,ww,len(A)); cx=np.bincount(i,ww*(gp[:,0]-off[:,0]),len(A))/n; cy=np.bincount(i,ww*(gp[:,1]-off[:,1]),len(A))/n
    P=np.c_[cx,cy][len(B):]
A=np.concatenate([B,P]); T=tilew(A); print('scales',len(B),len(P))
y,x=np.mgrid[0:H,0:W]/PX; n1,n2=noise(45),noise(45); xw=x+.022*n1+.006*noise(9); yw=y+.022*n2+.006*noise(9)
D,I=cKDTree(T).query(np.c_[xw.ravel(),yw.ravel()],k=8); s0=T[I[:,0]]; p=np.c_[xw.ravel(),yw.ravel()]
isB=(I[:,0]%len(A))<len(B); e=[];vert=[]
for k in range(1,8):
    s=T[I[:,k]]; L=np.hypot(*(s-s0).T); e.append((D[:,k]**2-D[:,0]**2)/(2*L)); vert.append(np.abs(s[:,0]-s0[:,0])/L)
e=np.array(e);vert=np.array(vert); vert=np.clip((vert-.35)/.45,0,1); vert=vert*vert*(3-2*vert)
fr=np.clip(noise(1.6,14)*.55+noise(3.2,16)*.35,-.3,2).ravel()               # the little stitched notches along the belly columns
nB=np.array([(I[:,k]%len(A))<len(B) for k in range(1,8)])
wd=np.where(isB&nB, .010+.026*vert+.020*fr*vert, .034+.004*fr*isB*vert)      # groove half width by edge
wd=np.where(isB&~nB,.034+.012*np.clip(fr,0,2)*vert,wd)
q=e-wd; kk=np.where(isB,45.,30.)
d=(-np.log(np.exp(-np.clip(q*kk,-30,60)).sum(0))/kk).reshape(H,W)+np.where(isB,.0,.004).reshape(H,W)     # smooth union rounds the corners
isB=G(isB.reshape(H,W).astype(float),.8); d*=PX
cell=r.standard_normal(len(A))[I[:,0]%len(A)].reshape(H,W)
wn2,fi,st,st2,sm=noise(3),noise(.7),noise(26,1.1),noise(3,2),noise(30); st4=noise(11,2.2)
def make(scale,gro,small=None,gloss=.4,k=0.,worn=None,streak=None,sh=.5,dome=1.):
    dd=d-k; g=1-np.clip((dd+.7)/1.6,0,1); g=g*g*(3-2*g); ins=np.clip(dd,0,None)
    R=np.where(isB>.5,7.,9.); hgt=(1-np.exp(-ins/R))*np.where(isB>.5,5.,8.)*dome; hgt=G(hgt,1.4); hx=(np.roll(hgt,-1,1)-np.roll(hgt,1,1))/2;hy=(np.roll(hgt,-1,0)-np.roll(hgt,1,0))/2
    nz=1/np.sqrt(1+hx**2+hy**2); lx,ly=-.35,-.6;lz=np.sqrt(1-lx*lx-ly*ly); s_=(-hx*lx-hy*ly+lz)*nz; rim=np.clip((s_-lz)/(1-lz),0,1)**2; dk=np.clip((lz-s_)/lz,0,1)
    a=C(scale)*isB[...,None]+C(small or scale)*(1-isB)[...,None]; a=a*(1+.045*cell+.035*n1+.02*wn2)[...,None]
    if streak: a+=(C(streak)-a)*np.clip(.35+.5*st,0,.95)[...,None]
    if worn: qn=np.clip((np.exp(-ins/9.)*.75+.62*st4+.5*sm-.72)*2.2,0,1); a+=(C(worn)-a)*(qn*.85)[...,None]
    a*=(1-.38*dk)[...,None]; hi=255*(.6+.4*a/np.maximum(a.max(2,keepdims=True),1)); a+=(hi-a)*np.clip(gloss*rim*(.75+.3*wn2),0,.8)[...,None]
    a*=1-sh*.45*np.exp(-ins/2.2)[...,None]
    gc=C(gro)*(1+.09*st2+.05*fi-.18*sh*np.exp(-np.clip(-dd,0,None)/1.5))[...,None]
    return np.clip((a*(1-g[...,None])+gc*g[...,None])*(1+.012*fi)[...,None],0,255)
Rz={'black-charcoal':dict(scale='#1c1d22',gro='#4d5360',gloss=.75),'black-grey':dict(scale='#1c1b1e',gro='#adb0a1',gloss=.7),
'black-lime':dict(scale='#15171c',gro='#95cc3a',gloss=.55),'grey-grey':dict(scale='#d3cbb4',small='#c3bba6',gro='#e9e5d8',gloss=.3,sh=.25),
'brown-caramel':dict(scale='#5e4838',small='#57382b',gro='#a0742e',gloss=.22),'brown-blue':dict(scale='#46281f',gro='#525879',gloss=.22),
'brown-copper':dict(scale='#64291b',streak='#30140f',gro='#c57d36',worn='#dca27a',gloss=.25),'black-brown':dict(scale='#1f1e1e',gro='#7a4a3c',gloss=.75),
'navy-brown':dict(scale='#53545e',gro='#33251f',gloss=.35,sh=.4)}
SH={'black-charcoal':.36,'black-grey':.32,'black-lime':.30,'grey-grey':.22,'brown-caramel':.2,'brown-blue':.22,'brown-copper':.22,'black-brown':.38,'navy-brown':.26}
if __name__=='__main__':
    Dr=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'; raw=open(Dr+'swatches.json').read();j=json.loads(raw)
    for mt in j['materials']:
        n=mt['id'].replace('split-tone-gator-leather-','')
        if mt['id'].startswith('split-tone') and n in Rz:
            im=Image.fromarray(make(**Rz[n]).astype(np.uint8)); cx=int(CX*PX)
            im.save(Dr+mt['tile'],quality=88,subsampling=0); im.save(S+'sp/'+n+'.png'); im.crop((cx-60-90,300,cx-60+390,780)).resize((256,256),Image.LANCZOS).save(Dr+mt['chip'],quality=92)
            mt['tileInches']=TW;mt['noLift']=True;mt['sheen']=SH[n];mt['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
    json.dump(j,open(Dr+'swatches.json','w'),ensure_ascii=False,indent=1)
