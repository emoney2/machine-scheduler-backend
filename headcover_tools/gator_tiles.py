"""Gator swatch tiles: the TPC Louisiana (D1038) scale pattern coloured from Justin's swatch photos (Dec 30 2026).
Writes <id>-hide.jpg and <id>-chip.jpg to ./gator_out. The shine itself is `sheen` in swatches.json, lit by the Studio."""
import numpy as np, json, sys, os
from PIL import Image
from scipy.ndimage import gaussian_filter, distance_transform_edt, maximum_filter, zoom
S=os.path.dirname(os.path.abspath(__file__))+'/'
OUT='gator_out/'; os.makedirs(OUT,exist_ok=True)
G=lambda a,s:gaussian_filter(a,s,mode='wrap')
src=np.array(Image.open(S+'gator_pattern.jpg').convert('L')).astype(float)
src=np.roll(src,-190,1)   # the big belly scales run down the middle of the front, small ones on the sides
HH,WW=src.shape
flat=src-G(src,45); flat/=flat.std()                       # lighting evened out
hp=src-G(src,7); hp/=hp.std()
line=np.clip(np.abs(G(hp,.8))-.75,0,1.2)/1.2               # creases between scales
P=lambda a:np.pad(a,80,mode='wrap'); U=lambda a:a[80:-80,80:-80]
dist=U(distance_transform_edt(P(line)<.25))
size=G(U(maximum_filter(P(dist),21)),12)                    # how big the scales are here
small=np.clip((17-size)/7,0,1)
dome=1-np.exp(-dist/5.0)
h=G(dome*6+flat*.55,1.3)
gx=(np.roll(h,-1,1)-np.roll(h,1,1))/2; gy=(np.roll(h,-1,0)-np.roll(h,1,0))/2
rng=np.random.default_rng(4)
def noise(s): n=G(rng.standard_normal((HH,WW)),s); return n/n.std()
n1,n2,n3,fine,sp=noise(28),noise(9),noise(60),noise(.7),noise(.55)
nz=1.0/np.sqrt(1+(gx*.9)**2+(gy*.9)**2); nx=-gx*.9*nz; ny=-gy*.9*nz
def spec(lx,ly,p): 
    lz=np.sqrt(1-lx*lx-ly*ly); return np.clip(nx*lx+ny*ly+nz*lz,0,1)**p
rim=spec(-.35,-.55,26)*(1-line*.3)                          # light catching the top edge of each scale
pool=np.clip(n1*.6+n3*.5-.35,0,1.5)/1.5                     # soft window reflections on the big flat scales
pool=G(pool*np.clip(dist/6,0,1),1.5)*(.75+.25*np.clip(n2,-1,1))
ridge=np.clip(G(hp,.7)-.55,0,1.6)/1.6                        # raised thin edges that catch light
groove=np.clip(-G(hp,.9)-.55,0,1.8)/1.8
def crack(s):
    a=noise(s); b=noise(s*.6); return np.clip(1-np.abs(a)*5,0,1)*.7+np.clip(1-np.abs(b)*5,0,1)*.5
noise1=noise(1.4)
web=np.clip(crack(3.2)+crack(5)*.8,0,1.3)                    # fine pull-up crackle for the rustic hides
SC=np.array(Image.open(S+'gator_scales.png').convert('L')).astype(float)/255   # how high each scale stands
_y=[0,100,200,250,350,480,580,680,822]; _l=[300,310,300,300,305,290,275,262,300]; _r=[690,685,670,650,650,650,670,680,690]   # the strip of small scales
_Y,_X=np.mgrid[0:HH,0:WW]; _X=(_X+190)%WW; ZONE=G(((_X>np.interp(_Y,_y,_l))&(_X<np.interp(_Y,_y,_r))).astype(float),7)
SCH=G(SC,.8)-G(SC,4)   # just the thin creases between the small scales
C=lambda s:np.array([int(s[i:i+2],16) for i in (1,3,5)],float)
def make(base,dark,light,contrast=1.35,gloss=.3,sheen=.2,burn=0,burnc=None,metal=0,rustic=0,rub=None,glossc=None,soft=0):
    base,dark,light=C(base),C(dark),C(light)
    if soft:   # white and cream: flat scales with thin creases, no puffed middle (Justin, Dec 30); the side scales outlined, not dotted
        big=np.clip(-flat-.35,0,2.2)/2.2*.75+groove*.35; side=np.clip(-SCH-.012,0,.09)/.09*.62
        c=base+(dark-base)*np.clip(soft*(big*(1-ZONE)+side*ZONE),0,1)[...,None]
        m=G(c.mean(2),30); c=c*(m.max()/m)[...,None]   # the sides exactly as light as the middle
        c=c+(light-c)*(ridge*.30*(1-ZONE))[...,None]
        return np.clip(c*(1+.012*fine[...,None]),0,255)
    v=np.clip(flat*.36*contrast,-1,1)[...,None]
    c=np.where(v<0,base+(dark-base)*(-v),base+(light-base)*v)
    c=c*(1+.025*fine[...,None])
    if burn:
        k=1.25*burn*small*np.clip((dist-1)/4,0,1)*np.clip(.8+.35*n2,0,1.2); c+=(C(burnc)-c)*np.clip(k,0,1)[...,None]
    if rustic:
        m=np.clip(.45+.10*n2+.34*n1,0,1); e=np.clip(line*.8+.55*(1-dome),0,1)
        k=np.clip(rustic*(e*.65+m*(.30+1.0*web)*(1-.4*e)),0,1)*(.8+.2*np.clip(fine,-1,1)); c+=(C(rub)-c)*np.clip(k,0,1)[...,None]
    c+=(dark*.75-c)*(groove*.55)[...,None]; c+=(light-c)*(ridge*.35)[...,None]
    gc=C(glossc) if glossc else 255*(.70+.30*base/base.max())
    if metal:
        k=metal*(.035*sp+.05*noise1+.18*(gy*-.9)); c=c*(1+np.clip(k,-.45,.55)[...,None])
    a=np.clip(gloss*(rim*1.0+ridge*np.clip(.75+.45*n2,.1,1.4)),0,.92)[...,None]
    return np.clip(c+(gc-c)*a,0,255)
R={
# base, groove, light
'gator-leather-kelly-green':dict(base='#27754a',dark='#0e4426',light='#4b9d6c',gloss=.24,sheen=.26),
'gator-leather-metallic-copper':dict(base='#c56a46',dark='#743017',light='#e29573',gloss=.38,sheen=.30,metal=1),
'rustic-gator-leather-cognac':dict(base='#573a2e',dark='#2a1a17',light='#7a5442',gloss=.08,sheen=.12,rustic=1.0,rub='#a5683f'),
'rustic-gator-leather-brown':dict(base='#3f3530',dark='#1c1614',light='#5d5049',gloss=.10,sheen=.07,rustic=.85,rub='#83695a'),
'rustic-gator-leather-black':dict(base='#2c2d31',dark='#131316',light='#474950',gloss=.12,sheen=.12,rustic=.80,rub='#6d7078'),
'gator-leather-pink':dict(base='#e8a099',dark='#c87068',light='#f6c4bd',gloss=.16,sheen=.10,burn=.40,burnc='#d9857a'),
'gator-leather-cream':dict(soft=1.0,base='#e4dcbd',dark='#b8ad88',light='#f3edd6',gloss=.28,sheen=.14),
'gator-leather-metallic-steel':dict(base='#53555f',dark='#22242c',light='#85868f',gloss=.24,sheen=.20,metal=1.1),
'gator-leather-metallic-silver':dict(base='#e0e1e0',dark='#8b8e90',light='#f6f6f5',gloss=.35,sheen=.25,metal=.8),
'gator-leather-metallic-gold':dict(base='#cc9c45',dark='#84591a',light='#ecc77e',gloss=.34,sheen=.28,metal=1),
'gator-leather-navy-blue':dict(base='#2c3646',dark='#151b27',light='#4a566a',gloss=.18,sheen=.07),
'gator-leather-red':dict(base='#8a1826',dark='#4a0712',light='#b53a48',gloss=.20,sheen=.22,burn=.45,burnc='#560a17'),
'gator-leather-orange':dict(base='#e27a1f',dark='#a94b0c',light='#f59b4c',gloss=.34,sheen=.24),
'gator-leather-dark-grey':dict(base='#5b5f5f',dark='#333636',light='#808585',gloss=.24,sheen=.14),
'gator-leather-black':dict(base='#29292c',dark='#0e0e10',light='#46464a',gloss=.26,sheen=.13),
'gator-leather-yellow':dict(base='#f6cf1f',dark='#c69a08',light='#fbe25e',gloss=.18,sheen=.10,burn=.30,burnc='#dcb00c'),
'gator-leather-white':dict(soft=1.0,base='#fbfaf8',dark='#d2d0cc',light='#ffffff',gloss=.10,sheen=.12,contrast=.8),
'gator-leather-cognac':dict(base='#985228',dark='#4e2510',light='#c4824a',gloss=.30,sheen=.18,burn=.80,burnc='#47200f'),
'gator-leather-brown':dict(base='#2d1b13',dark='#0e0705',light='#46302a',gloss=.22,sheen=.40),
'gator-leather-light-grey':dict(base='#9ba29d',dark='#6e7571',light='#bcc2bd',gloss=.32,sheen=.26),
'gator-leather-dark-green':dict(base='#1f4d42',dark='#0b231f',light='#46776a',gloss=.24,sheen=.16,burn=.35,burnc='#12332c'),
'gator-leather-denim':dict(base='#3f4f6b',dark='#1b2438',light='#76869f',gloss=.22,sheen=.22,burn=.55,burnc='#25314a'),
'gator-leather-light-blue':dict(base='#69a4da',dark='#3f78b0',light='#95c3ec',gloss=.28,sheen=.16),
}
if __name__=='__main__':
    for k in R:
        t=Image.fromarray(np.uint8(make(**R[k]))); t.resize((800,658),Image.LANCZOS).save(OUT+k+'-hide.jpg',quality=88,subsampling=0)
        t.crop((60,150,420,510)).resize((256,256),Image.LANCZOS).save(OUT+k+'-chip.jpg',quality=88)
