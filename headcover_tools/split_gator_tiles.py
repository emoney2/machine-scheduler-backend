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
K=2; up=lambda a,o=3:zoom(np.pad(a,60,mode='wrap'),K,order=o)[60*K:-60*K,60*K:-60*K]
def dist(m): q=zoom(np.pad(m,60,mode='wrap').astype(float),K,order=1)>.45; return (distance_transform_edt(~q)/K)[60*K:-60*K,60*K:-60*K]
wob=up(noise(4)); lng=G((ridge(flat,(4,6))),2); lng=np.clip(up(lng/np.percentile(lng,98)),0,1.2)       # the long creases are the wide ones
db,dz,dh=dist(belly),dist(zone),dist(hor); Zn=np.clip(up(ZONE,1),0,1); sh_=lambda x:np.clip(x,0,1)**2*(3-2*np.clip(x,0,1))
SH3,SW3=db.shape; r=np.random.default_rng(9); gn=lambda a,b=None:(lambda z:z/z.std())(gaussian_filter(r.standard_normal((SH3,SW3)),(a,b or a),mode='wrap'))
st,st2,sm,st4=gn(1.1,26),gn(3,2),gn(30),gn(3,14); st6=gn(6,1.5); Fi,N1,N2=up(fine),up(n1),up(n2); hx=lambda c:'#%02x%02x%02x'%tuple(int(np.clip(v,0,255)) for v in c)
def two(scale,gro,small=None,gloss=.25,k=1.,streak=None,worn=None,lift=1.55,drk=.45):
    b=C(scale); a=make(base=scale,dark=hx(b*drk),light=hx(np.minimum(b*lift+12,255)),gloss=gloss,contrast=1.1)      # same recipe as the solid gators
    a=np.stack([up(a[...,i]) for i in range(3)],-1)
    if small: a*=1+(C(small)/b-1)*Zn[...,None]
    if streak: a+=(C(streak)-a)*np.clip(.35+.5*st,0,.95)[...,None]
    d=np.minimum(db,dz)
    if worn: qn=np.clip((np.exp(-d/7.)*.75+.5*st4+.4*sm-.95)*1.8,0,1)*(1-.75*Zn); a+=(C(worn)-a)*(qn*.7)[...,None]
    wb=(1.0+.2*wob)*k; wh=(2.1+.35*wob+.5*np.clip(st6,-1,1.6))*k; wz=(1.12+.25*wob)*k
    db_=np.minimum(db-wb,dh-wh); gb=1-sh_((db_+.6)/1.4); gz=(1-sh_((dz-wz+.6)/1.4)); g=np.maximum(gb,gz)[...,None]; tint=.20*np.exp(-np.clip(np.minimum(db_,dz-wz),0,None)/2.5)[...,None]
    edge=np.minimum(db_,dz-wz); a+=(C(gro)-a)*tint; a*=1-.28*np.exp(-np.clip(edge,0,None)/1.3)[...,None]
    gc=C(gro)*(1+.08*st2+.05*Fi)[...,None]*(1-.14*np.exp(-np.abs(edge)/.8))[...,None]
    return np.clip(a*(1-g)+gc*g,0,255)
Rz={'black-charcoal':dict(scale='#1f2026',gro='#5a6170',gloss=.3),'black-grey':dict(scale='#1f1e21',gro='#b4b7a8',gloss=.3),
'black-lime':dict(scale='#171a20',gro='#9bd43c',gloss=.25),'grey-grey':dict(scale='#cfc7b0',small='#c1b9a4',gro='#f0ecdf',gloss=.2,lift=1.12,drk=.8),
'brown-caramel':dict(scale='#5e4838',small='#57382b',gro='#b07f32',gloss=.2),'brown-blue':dict(scale='#46281f',gro='#5b638a',gloss=.2),
'brown-copper':dict(scale='#6b2d1e',streak='#33160f',gro='#d18638',worn='#dca27a',gloss=.22),'black-brown':dict(scale='#201f1f',gro='#8a5443',gloss=.3),
'navy-brown':dict(scale='#565863',gro='#2b1f19',gloss=.25)}
SHN={'black-charcoal':.36,'black-grey':.32,'black-lime':.30,'grey-grey':.22,'brown-caramel':.2,'brown-blue':.22,'brown-copper':.22,'black-brown':.38,'navy-brown':.26}
if __name__=='__main__':
    Dr=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'; j=json.load(open(Dr+'swatches.json'))
    for mt in j['materials']:
        n=mt['id'].replace('split-tone-gator-leather-','')
        if mt['id'].startswith('split-tone') and n in Rz:
            im=Image.fromarray(two(**Rz[n]).astype(np.uint8)).resize((1500,1233),Image.LANCZOS)
            im.save(Dr+mt['tile'],quality=88,subsampling=0); im.save(S+'sp/'+n+'.png'); im.crop((90,225,630,765)).resize((256,256),Image.LANCZOS).save(Dr+mt['chip'],quality=92)
            mt['tileInches']=6.667;mt['noLift']=True;mt['sheen']=SHN[n];mt['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
    json.dump(j,open(Dr+'swatches.json','w'),ensure_ascii=False,indent=1)
