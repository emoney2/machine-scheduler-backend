import json,sys,numpy as np
from PIL import Image
from scipy.ndimage import median_filter,gaussian_filter as G
S='/tmp/claude-0/s/148086320097/scratchpad/';D=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'
T={'black':(41,41,44),'brown':(70,56,49),'cognac':(158,99,63)}; V={'black':12,'brown':16,'cognac':34}; sh={'black':.10,'brown':.16,'cognac':.06}
raw=open(D+'swatches.json').read();j=json.loads(raw)
for m in j['materials']:
    k=m['id'].replace('weave-leather-','')
    if m['id'].startswith('weave-leather-'):
        a=np.array(Image.open(S+f'wv/{k}.png')).astype(float);L=a.mean(2)
        md=median_filter(L,13,mode='wrap'); bad=G(((L-md)>(30 if k=='black' else 60)).astype(float),1.6,mode='wrap')>.12   # lint and specks
        if k=='black' : a=np.where(bad[...,None],np.stack([median_filter(a[...,i],13,mode='wrap') for i in range(3)],-1),a)
        a=np.clip(a-V[k],2,None)
        if k!='cognac': L=a.mean(2,keepdims=True); a=L+(a-L)*.15
        a*=np.array(T[k])/a.mean((0,1)); c={'black':1.5,'brown':.72,'cognac':1.0}[k]; L=a.mean(2,keepdims=True); a*=np.clip(L.mean()+(L-L.mean())*c,6,None)/np.maximum(L,1)
        im=Image.fromarray(np.clip(a,0,255).astype(np.uint8))
        im.save(D+m['tile'],quality=86,subsampling=0); im.crop((60,60,460,460)).resize((256,256),Image.LANCZOS).save(D+m['chip'],quality=92)
        m['tileInches']=round(im.width/150,2);m['noLift']=True;m['sheen']=sh[k];m['hex']='#%02x%02x%02x'%im.resize((1,1),Image.BOX).getpixel((0,0))
json.dump(j,open(D+'swatches.json','w'),ensure_ascii=False,indent=1 if raw.startswith('{\n "') else None)
