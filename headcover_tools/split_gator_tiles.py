# Split-tone gators on Justin's approved gator layout: scales in one colour, every groove in the other (Dec 30)
import sys,json;sys.path.insert(0,'/tmp/claude-0/s/148086320097/scratchpad');sys.path.insert(0,'/tmp/claude-0/s/148086320097/scratchpad/sp')
from m import *
from skimage.segmentation import watershed,find_boundaries
from skimage.feature import peak_local_max
Fp=pad(flat); s=G(flat,3.2); sp_=pad(s); zp=pad(ZONE)>.42
pk=peak_local_max(-sp_,min_distance=7,labels=zp.astype(int)); mk=np.zeros(Fp.shape,int); mk[tuple(pk.T)]=np.arange(1,len(pk)+1)
ws=watershed(pad(G(flat,1.5)),mk,mask=zp); zone=un(find_boundaries(ws,mode='inner')&zp); print('small scales',len(pk))
belly=belly&(ZONE<.42)
from scipy.ndimage import convolve,binary_opening
def prune(m,n):      # trim stray ticks shorter than n
    m=pad(m).copy(); N8=np.ones((3,3)); full=m.copy(); 
    for _ in range(n): m&=~((convolve(m.astype(int),N8,mode='constant')-m)<=1)
    ends=m&((convolve(m.astype(int),N8,mode='constant')-m)<=1)
    for _ in range(n): ends=(binary_dilation(ends,N8)&full)|ends
    return un(m|ends)
def clean(m):        # fill pin-hole loops, re-thin, trim, drop loose bits
    q=pad(m); q=binary_dilation(q,np.ones((3,3))); l,n=label(~q); c=np.bincount(l.ravel()); q|=(c<150)[l]; q=skeletonize(q); q=un(q)
    q=prune(q,12); l,n=label(pad(q),np.ones((3,3))); c=np.bincount(l.ravel()); c[0]=0; return un((c>70)[l])
belly=clean(belly)
hor=un(binary_opening(binary_dilation(pad(belly),np.ones((3,3))),np.ones((1,13)))); hor=belly&binary_dilation(hor,np.ones((3,3)))
# side scales: bigger, rounded, drawn cell by cell (Justin: "a little less small")
from scipy.spatial import cKDTree
rr=np.random.default_rng(12); ZB=ZONE; near=binary_dilation(ZB>.5,iterations=46); inside=ZB>.5
size=lambda y,x:40+8*np.clip(1-distance_transform_edt(inside)[y,x]/110,0,1)
dmap=40+8*np.clip(1-distance_transform_edt(inside)/110,0,1); Pt=[]
for _ in range(40000):
    y_,x_=rr.integers(0,HH),rr.integers(0,WW)
    if not near[y_,x_]: continue
    s_=dmap[y_,x_]*.80
    if Pt:
        q=np.array(Pt,float); dy=np.abs(q[:,0]-y_);dy=np.minimum(dy,HH-dy);dx=np.abs(q[:,1]-x_);dx=np.minimum(dx,WW-dx)
        if (dx*dx+dy*dy).min()<s_*s_: continue
    Pt.append((y_,x_))
Pt=np.array(Pt,float); tl=lambda s:np.concatenate([s+[i*HH,j*WW] for i in(-1,0,1) for j in(-1,0,1)]); Of=np.array([[i*HH,j*WW] for i in(-1,0,1) for j in(-1,0,1)],float)
gy,gx=np.nonzero(near[::3,::3]); gp=np.c_[gy*3.,gx*3.]; ww=1/dmap[gy*3,gx*3]**2
for _ in range(8):
    _,i=cKDTree(tl(Pt)).query(gp); o=Of[i//len(Pt)]; i%=len(Pt); n_=np.maximum(np.bincount(i,ww,len(Pt)),1e-9); Pt=np.c_[np.bincount(i,ww*(gp[:,0]-o[:,0]),len(Pt))/n_,np.bincount(i,ww*(gp[:,1]-o[:,1]),len(Pt))/n_]
Pt[:,0]%=HH;Pt[:,1]%=WW; mine=ZB[Pt[:,0].astype(int)%HH,Pt[:,1].astype(int)%WW]>.5; print('side scales now',mine.sum())
yy,xx=np.mgrid[0:HH*2,0:WW*2]/2.; w1,w2=noise(22),noise(22); u2=lambda a:zoom(np.pad(a,60,mode='wrap'),2,order=1)[120:-120,120:-120]
pq=np.c_[(yy+2.6*u2(w1)).ravel(),(xx+2.6*u2(w2)).ravel()]; T_=tl(Pt); D_,I_=cKDTree(T_).query(pq,k=8); s0=T_[I_[:,0]]
e_=np.array([(D_[:,k]**2-D_[:,0]**2)/(2*np.hypot(*(T_[I_[:,k]]-s0).T)) for k in range(1,8)]); kr=.20
dzc=(-np.log(np.exp(-np.clip(e_*kr,-30,60)).sum(0))/kr).reshape(HH*2,WW*2); side=mine[I_[:,0]%len(Pt)].reshape(HH*2,WW*2)     # rounded distance to each scale's edge
belly=belly&~side[::2,::2]
K=2; up=lambda a,o=3:zoom(np.pad(a,60,mode='wrap'),K,order=o)[60*K:-60*K,60*K:-60*K]
def dist(m): q=zoom(np.pad(m,60,mode='wrap').astype(float),K,order=1)>.45; return (distance_transform_edt(~q)/K)[60*K:-60*K,60*K:-60*K]
wob=up(noise(4)); lng=G((ridge(flat,(4,6))),2); lng=np.clip(up(lng/np.percentile(lng,98)),0,1.2)       # the long creases are the wide ones
hor=hor&~side[::2,::2]; db,dh=dist(belly),dist(hor); dz=np.where(side,np.maximum(dzc,-3),99.); rimout=distance_transform_edt(~side)/2; Zn=gaussian_filter(side.astype(float),1.); sh_=lambda x:np.clip(x,0,1)**2*(3-2*np.clip(x,0,1))
SH3,SW3=db.shape; r=np.random.default_rng(9); gn=lambda a,b=None:(lambda z:z/z.std())(gaussian_filter(r.standard_normal((SH3,SW3)),(a,b or a),mode='wrap'))
st,st2,sm,st4=gn(1.1,26),gn(3,2),gn(30),gn(3,14); st6=gn(6,1.5); st7=gn(9,1.8); Fi,N1,N2=up(fine),up(n1),up(n2); hx=lambda c:'#%02x%02x%02x'%tuple(int(np.clip(v,0,255)) for v in c)
def two(scale,gro,small=None,gloss=.25,k=1.,streak=None,worn=None,lift=1.55,drk=.45,copper=None):
    b=C(scale); a=make(base=scale,dark=hx(b*drk),light=hx(np.minimum(b*lift+12,255)),gloss=gloss,contrast=1.1)      # same recipe as the solid gators
    a=np.stack([up(a[...,i]) for i in range(3)],-1)
    ins=np.clip(dz-1.6,0,None); hh_=gaussian_filter((1-np.exp(-np.where(side,ins,0)/4.5))*6,1.6,mode='wrap'); hxx=(np.roll(hh_,-1,1)-np.roll(hh_,1,1))/2;hyy=(np.roll(hh_,-1,0)-np.roll(hh_,1,0))/2
    nz_=1/np.sqrt(1+hxx**2+hyy**2); lz_=np.sqrt(1-.35**2-.6**2); sl=(hxx*.35+hyy*.6+lz_)*nz_; ri=np.clip((sl-lz_)/(1-lz_),0,1)**2; dk_=np.clip((lz_-sl)/lz_,0,1)
    z_=b*(1+.05*N2+.04*N1+.02*Fi)[...,None]*(1-.40*dk_)[...,None]; z_+=(255*(.6+.4*z_/np.maximum(z_.max(2,keepdims=True),1))-z_)*(gloss*1.3*ri)[...,None]
    a=a*(1-Zn[...,None])+z_*Zn[...,None]
    if small: a*=1+(C(small)/b-1)*Zn[...,None]
    if streak: a+=(C(streak)-a)*np.clip(.35+.5*st,0,.95)[...,None]
    d=np.minimum(db,dz)
    if worn: qn=np.clip((np.exp(-d/7.)*.75+.5*st4+.4*sm-.95)*1.8,0,1)*(1-.5*Zn); a+=(C(worn)-a)*(qn*.7)[...,None]
    if copper:      # his "Bronze": copper creases with a ragged copper edge along the long ones, and a faint copper glow brushed over dark oxblood scales
        dl=np.where(side,99,dh); fr_=gaussian_filter(st7,.6)
        q1=np.clip((np.exp(-np.clip(dl-2.5,0,None)/6.5)*1.15+.30*fr_-.40)*3,0,1); q0=np.clip((np.exp(-np.clip(np.where(side,dz,np.minimum(db,rimout))-1.5,0,None)/2.2)*1.1+.18*st2-.40)*2.4,0,1)
        q2=np.clip(.02+.10*st4+.13*sm,0,.40)*(1-.4*Zn); q=np.clip(np.maximum(q1*.95,np.maximum(q0*.75,q2)),0,1); rg=np.clip(.5+.35*N1+.25*st4,0,1)[...,None]
        cc=C(copper)*(1-rg)+np.array([255,206,166.])*rg; a+=(cc-a)*q[...,None]
    wb=(1.0+.2*wob)*k; wh=(2.1+.35*wob+.5*np.clip(st6,-1,1.6))*k; wz=(1.55+.2*wob)*k
    db_=np.minimum(np.minimum(db-wb,dh-wh),np.where(side,99,rimout-.9)); gb=1-sh_((db_+.6)/1.4); gz=(1-sh_((dz-wz+.6)/1.4)); g=np.maximum(gb,gz)[...,None]; tint=.20*np.exp(-np.clip(np.minimum(db_,dz-wz),0,None)/2.5)[...,None]
    edge=np.minimum(db_,dz-wz); a+=(C(gro)-a)*tint; a*=1-.28*np.exp(-np.clip(edge,0,None)/1.3)[...,None]
    gc=C(gro)*(1+.08*st2+.05*Fi)[...,None]*(1-.14*np.exp(-np.abs(edge)/.8))[...,None]
    return np.clip(a*(1-g)+gc*g,0,255)
Rz={'black-charcoal':dict(scale='#1f2026',gro='#5a6170',gloss=.3),'black-grey':dict(scale='#1f1e21',gro='#b4b7a8',gloss=.3),
'black-lime':dict(scale='#171a20',gro='#9bd43c',gloss=.25),'grey-grey':dict(scale='#cfc7b0',small='#c1b9a4',gro='#f0ecdf',gloss=.2,lift=1.12,drk=.8),
'brown-caramel':dict(scale='#5e4838',small='#57382b',gro='#b07f32',gloss=.2),'brown-blue':dict(scale='#46281f',gro='#5b638a',gloss=.2),
'brown-copper':dict(scale='#5a2219',streak='#260f0b',gro='#ea9259',copper='#dc8450',gloss=.4,k=1.5),'black-brown':dict(scale='#201f1f',gro='#8a5443',gloss=.3),
'navy-brown':dict(scale='#565863',gro='#2b1f19',gloss=.25)}
SHN={'black-charcoal':.36,'black-grey':.32,'black-lime':.30,'grey-grey':.22,'brown-caramel':.2,'brown-blue':.22,'brown-copper':.42,'black-brown':.38,'navy-brown':.26}
if __name__=='__main__':
    Dr=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'; j=json.load(open(Dr+'swatches.json'))
    for mt in j['materials']:
        n=mt['id'].replace('split-tone-gator-leather-','')
        if mt['id'].startswith('split-tone') and n in Rz:
            im=Image.fromarray(two(**Rz[n]).astype(np.uint8)).resize((1500,1233),Image.LANCZOS)
            TI=8.5; im=Image.fromarray(np.roll(np.array(im),int(round((4.634/TI-.695)*im.width)),1))      # everything bigger, belly kept centred on the cover
            im.save(Dr+mt['tile'],quality=88,subsampling=0); im.save(S+'sp/'+n+'.png'); im.crop((330,225,810,705)).resize((256,256),Image.LANCZOS).save(Dr+mt['chip'],quality=92)
            mt['tileInches']=TI;mt['noLift']=True;mt['sheen']=SHN[n];mt['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
    json.dump(j,open(Dr+'swatches.json','w'),ensure_ascii=False,indent=1)
