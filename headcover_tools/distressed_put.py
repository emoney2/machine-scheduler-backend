import json,sys,numpy as np
from PIL import Image
from scipy.ndimage import median_filter,gaussian_filter as G
S='/tmp/claude-0/s/148086320097/scratchpad/';D=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'
# colour the cover should average, contrast, shine
T={'dark-brown':((53,40,34),1.35,.07),'chestnut':((124,66,42),1.0,.07),'brown':((142,84,46),1.05,.06),'sand':((216,182,130),1.25,.04),'black':((39,39,41),1.35,.07),
'forest-green':((46,71,59),1.2,.06),'charcoal':((76,72,71),1.25,.05),'slate-grey':((125,122,115),1.1,.03),'navy-blue':((45,51,66),1.05,.04),'olive':((75,82,58),1.15,.05)}
raw=open(D+'swatches.json').read();j=json.loads(raw)
for m in j['materials']:
    k=m['id'].replace('distressed-leather-','')
    if m['id'].startswith('distressed-leather-') and k in T:
        t,c,s=T[k]; a=np.array(Image.open(S+f'dis/{k}.png')).astype(float); L=a.mean(2); md=median_filter(L,11,mode='wrap'); sig=(L-md).std()
        if k in('olive','navy-blue','charcoal','black','forest-green','brown'):
            bad=G(((L-md)>5.5*sig).astype(float),1.3,mode='wrap')>.15; a=np.where(bad[...,None],np.stack([median_filter(a[...,i],11,mode='wrap') for i in range(3)],-1),a)
        if k in('dark-brown','sand'):      # one hue all over: creases rub to a warm tan (dark brown) or a cream (sand)
            n=np.clip((L-md)/(4*sig)+.5*(L-L.mean())/L.std()/4,0,1)[...,None]; tn=np.array(t)/np.mean(t); hi=np.array([1.55,.95,.50]) if k=='dark-brown' else np.array([1.10,1.01,.89]); a=L[...,None]*(tn*(1-n)+hi*n)
        a*=np.array(t)/.875/a.mean((0,1)); L=a.mean(2,keepdims=True); a*=np.clip(L.mean()+(L-L.mean())*c,5,None)/np.maximum(L,1)
        mx=a.max(2,keepdims=True); a=np.where(mx>246,a*246/mx+(mx-246).clip(0,30)*np.array([.3,.55,.8]),a)      # pale creases stay warm
        im=Image.fromarray(np.clip(a,0,255).astype(np.uint8)); im.save(D+m['tile'],quality=86,subsampling=0); im.crop((300,300,780,780)).resize((256,256),Image.LANCZOS).save(D+m['chip'],quality=92)
        m['tileInches']=round(im.width/150,2);m['noLift']=True;m['sheen']=s;m['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
json.dump(j,open(D+'swatches.json','w'),ensure_ascii=False,indent=1 if raw.startswith('{\n "') else None)
