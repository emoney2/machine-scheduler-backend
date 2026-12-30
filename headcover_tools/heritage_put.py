import json,sys,os,numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter as G, map_coordinates
S='/tmp/claude-0/s/148086320097/scratchpad/';D=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'
j=json.load(open(D+'swatches.json'));sh={'black':.08,'charcoal':.14,'dark-green':.05,'red':.12,'navy-blue':.08,'light-grey':.03,'brown':.16,'light-brown':.05}
g=json.load(open(S+'her/gain.json')) if os.path.exists(S+'her/gain.json') else {}
def bend(a,seed,amp=26):   # soft wander so veins never line up in rows; still tiles seamlessly
    H,W=a.shape[:2]; r=np.random.default_rng(seed); y,x=np.mgrid[0:H,0:W].astype(float)
    n=lambda s:(lambda z:z/z.std())(G(r.standard_normal((H,W)),s,mode='wrap'))
    dy=amp*(n(75)*.75+n(38)*.3); dx=amp*(n(75)*.75+n(38)*.3)
    return np.stack([map_coordinates(a[...,i],[y+dy,x+dx],order=3,mode='grid-wrap') for i in range(3)],-1)
def fix(k,a):
    a=bend(a,len(k)*7+ord(k[0]))
    L=a.mean(2,keepdims=True)
    if k=='black': a=L*np.array([.985,.98,1.035]); a=np.clip((a-31)*1.42,6,255)
    if k=='charcoal':   # his is smooth with fine grey veins: ease the folds, bring the veins up
        l=L[...,0]; c=G(l,4,mode='wrap'); h=G(l,.5,mode='wrap')-c; m=l.mean(); co=c-m
        l=43+np.where(co<0,.35,.5)*co+np.where(h>0,2.7,.7)*h; a=np.clip(l,8,255)[...,None]*np.array([.99,.99,1.03])
    if k=='dark-green': n=np.clip((95-L)/50,0,1); a=a*(1-n)+(L*np.array([.93,1.05,1.0])*.92)*n
    if k=='brown':
        s=(a.max(2,keepdims=True)-a.min(2,keepdims=True))/(a.max(2,keepdims=True)+1); n=np.clip((.52-s)/.2,0,1)*np.clip((150-L)/40,0,1)
        a=a*(1-n)+L*np.array([1.36,.86,.78])*n
    return a*np.array(g.get(k,[1,1,1]))
for m in j['materials']:
    k=m['id'].replace('heritage-leather-','')
    if m['id'].startswith('heritage-leather-'):
        a=fix(k,np.array(Image.open(S+f'her/{k}.png')).astype(float)); im=Image.fromarray(np.clip(a,0,255).astype(np.uint8))
        im.save(D+m['tile'],quality=86,subsampling=0)
        im.crop((300,300,780,780)).resize((256,256),Image.LANCZOS).save(D+m['chip'],quality=92)
        m['tileInches']=round(im.width/150,2);m['noLift']=True;m['sheen']=sh[k];m['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
raw=open(D+'swatches.json').read();ind=1 if raw.startswith('{\n "') else (2 if raw.startswith('{\n  "') else None);json.dump(j,open(D+'swatches.json','w'),ensure_ascii=False,indent=ind)
