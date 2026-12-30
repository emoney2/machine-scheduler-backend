"""Gator swatch tiles and their shared relief: the TPC Louisiana (D1038) scale pattern, coloured from Justin's swatch photos
(Dec 30 2026). Writes to ./gator_out. Shine is `sheen` in swatches.json; the Studio lights the relief itself."""
import numpy as np, json, os, re
from PIL import Image
from scipy.ndimage import gaussian_filter, distance_transform_edt, label, maximum_filter
S=os.path.dirname(os.path.abspath(__file__))+'/'; OUT='gator_out/'; os.makedirs(OUT,exist_ok=True)
G=lambda a,s:gaussian_filter(a,s,mode='wrap')
src=np.roll(np.array(Image.open(S+'gator_pattern.jpg').convert('L')).astype(float),-190,1); HH,WW=src.shape
flat=src-G(src,40); flat/=flat.std()
hp=src-G(src,7); hp/=hp.std()
P=lambda a:np.pad(a,90,mode='wrap'); U=lambda a:a[90:-90,90:-90]
line=np.clip(np.abs(G(hp,.9))-.55,0,1.3)/1.3
from skimage.segmentation import watershed
from skimage.feature import peak_local_max
_y=[0,100,200,250,350,480,580,680,822]; _l=[300,310,300,300,305,290,275,262,300]; _r=[690,685,670,650,650,650,670,680,690]   # the strip of small scales, read off the pattern
_Y,_X=np.mgrid[0:HH,0:WW]; _X=(_X+190)%WW; _L=np.interp(_Y,_y,_l); _R=np.interp(_Y,_y,_r)
Z=G(((_X>_L)&(_X<_R)).astype(float),7)
# small scales read as dark bumps between light creases; the big ones as plain fields between dark creases
def cells(bnd,mind,sm):
    f=P(G(bnd,sm)); pk=peak_local_max(-f,min_distance=mind,exclude_border=False); m=np.zeros(f.shape,int); m[tuple(pk.T)]=np.arange(1,len(pk)+1)
    return U(watershed(f,m,watershed_line=False))
zs=cells(hp,7,2.6); inside=G(line,.8)<.16
big,nb=label((U(distance_transform_edt(P(inside)))>3.2)&(Z<.5))
pl=P(big);ii=distance_transform_edt(pl==0,return_distances=False,return_indices=True);bigf=U(pl[ii[0],ii[1]])
cell=np.where(Z<.5,bigf,zs+nb+1)
e=np.zeros((HH,WW),bool)
for ax in(0,1): e|=cell!=np.roll(cell,1,ax)
dsm=U(distance_transform_edt(P(~e))); dbg=U(distance_transform_edt(P(inside)))
dist=np.where(Z<.5,dbg,dsm)
_,cell=np.unique(cell,return_inverse=True); cell=cell.reshape(HH,WW); n=cell.max(); print('scales',n)
rng=np.random.default_rng(11); ids=np.arange(n+1)
r1,r2,tx,ty=(rng.standard_normal(n+1) for _ in range(4))
area=np.bincount(cell.ravel(),minlength=n+1)
yy,xx=np.mgrid[0:HH,0:WW]
def cen(v,N):  # circular mean, so cells over the edge keep one centre
    a=v*2*np.pi/N; c=np.bincount(cell.ravel(),np.cos(a).ravel(),n+1);s=np.bincount(cell.ravel(),np.sin(a).ravel(),n+1); return np.arctan2(s,c)*N/(2*np.pi)
cx,cy=cen(xx,WW)[cell],cen(yy,HH)[cell]
dx=(xx-cx+WW/2)%WW-WW/2; dy=(yy-cy+HH/2)%HH-HH/2
small=Z
def noise(s): v=G(rng.standard_normal((HH,WW)),s); return v/v.std()
n40,n14,n5,n2,n1=noise(40),noise(14),noise(5),noise(1.8),noise(.7)
# ---- relief: rounded edges, each scale tipped its own way, soft wrinkles, pores
edge=1-np.exp(-dist/(3.2+2.2*(1-small)))
bow=1-np.exp(-dist/14)
H=edge*5.2+bow*3.2+(tx[cell]*dx+ty[cell]*dy)*.020*(1-.35*small)*np.clip(dist/4,0,1)+n5*.16+n2*.10*np.clip(dist/5,0,1)+flat*.42
H=G(H,.9)
h8=np.clip((H-np.percentile(H,.3))/(np.percentile(H,99.8)-np.percentile(H,.3)),0,1)
# ---- tone: the pattern's own shading plus scale to scale and within scale differences
def ridge(s): a=np.abs(noise(s)); return np.clip(1-a*3.6,0,1)
def fib(s):   # fine fibres: thin breaks running with the hide, none of them long
    a=gaussian_filter(rng.standard_normal((HH,WW)),(s*.8,s*2.2),mode='wrap'); b=gaussian_filter(rng.standard_normal((HH,WW)),(s*2.2,s*.8),mode='wrap')
    return np.maximum(np.clip(1-np.abs(a/a.std())*5,0,1),np.clip(1-np.abs(b/b.std())*5,0,1))
web=np.clip((fib(1.6)*.8+fib(2.8)*.7)*np.clip(.55+.5*n5,0,1.2),0,1); web=G(web,.5)
C=lambda s:np.array([int(s[i:i+2],16) for i in (1,3,5)],float)
_d=json.load(open(S+'gator_recipes.json')); R=_d['recipes']
def lut(k,base): return np.array(_d['ranges'][k])*C(base)   # the real swatch's colours, darkest crease to lightest scale
def make(k):
    r=R[k]; T=lut(k,r['base']); c0=C(r['base'])
    # soften the ramp: photo highlights are shine, which the Studio lights itself
    T=c0+(T-c0)*np.where(np.arange(24)[:,None]<12,r.get('deep',.85),r.get('lift',.45))
    v=flat*.62+r1[cell]*r.get('vary',.32)+n14*.22+n40*.16+n5*.10-1.15*np.exp(-dist/1.5)*(1-.45*Z)-.30*np.exp(-dist/6)+.25*bow
    v-=r.get('burn',0)*small*np.clip(dist/4,0,1)*(1.0+.5*r2[cell])
    v=(v-np.median(v))/v.std()
    from math import erf
    pct=np.clip(.5+.5*np.tanh(v*.72),0,1)*23
    c=np.stack([np.interp(pct,np.arange(24),T[:,j]) for j in range(3)],-1)
    if r.get('rub'):
        w=r['wear']; worn=np.clip(.42+.22*G(r2[cell],2.5)*(1-.6*Z)+.20*n14+.20*n40,0,1)            # some scales worn, some still dark
        e=np.exp(-dist/3.0)
        m=np.clip(w*(.50*e*(.55+.6*worn)+worn*(.22+.70*web)),0,.95)
        c=c+(C(r['rub'])*(1+.10*n2[...,None])-c)*m[...,None]
        dk=np.clip((-.05+.45*G(r1[cell],2.5)*(1-.5*Z)+.32*n14),0,1)*np.clip(dist/5,0,1)*(1-worn)*.75; c=c*(1-np.minimum(dk,.6)*.6)[...,None]
    c=c*(1+.020*n1+.018*n2)[...,None]
    if r.get('metal'): c=c*(1+r['metal']*(.012*n1+.03*n2+.035*n5))[...,None]
    return np.clip(c,0,255)
if __name__=='__main__':
    im=Image.fromarray(np.uint8(255*h8)); im.resize((800,658),Image.LANCZOS).save(OUT+'gator-relief.png'); hexes={}
    for k in R:
        t=Image.fromarray(np.uint8(make(k))); t2=t.resize((800,658),Image.LANCZOS); t2.save(OUT+k+'-hide.jpg',quality=88,subsampling=0)
        a=np.array(t2).reshape(-1,3)/255.; hexes[k]='#%02x%02x%02x'%tuple(np.round(((a**2.2).mean(0))**(1/2.2)*255).astype(int))
        # the picker's little square gets some light on it
        gy,gx=np.gradient(H); L=np.clip(1+(-gx*.35-gy*.6)*.35,.6,1.35)[...,None]
        Image.fromarray(np.uint8(np.clip(np.array(t)*L,0,255))).crop((560,150,920,510)).resize((256,256),Image.LANCZOS).save(OUT+k+'-chip.jpg',quality=88)
    json.dump(hexes,open(OUT+'hex.json','w'),indent=1)
