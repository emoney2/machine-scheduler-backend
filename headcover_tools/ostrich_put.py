import json
from PIL import Image
import sys,numpy as np
g=json.load(open('/tmp/claude-0/s/148086320097/scratchpad/ost/gain.json'))
S='/tmp/claude-0/s/148086320097/scratchpad/';D=(sys.argv[1] if len(sys.argv)>1 else S+'data/new')+'/swatches/'
j=json.load(open(D+'swatches.json'));sh={'black':.10,'light-brown':.06,'brown':.04,'tan':.04}
for m in j['materials']:
    k=m['id'].replace('ostrich-leather-','')
    if m['id'].startswith('ostrich-leather-') and k in sh:
        a=np.array(Image.open(S+f'ost/{k}.png')).astype(float)
        if k=='black': L=a.mean(2,keepdims=True);a=L*np.array([.985,.985,1.05])+(a-L)*.12
        else: a=a*np.array(g[k])
        im=Image.fromarray(np.clip(a,0,255).astype(np.uint8));im.save(D+m['tile'],quality=88,subsampling=0)
        im.crop((300,300,684,684)).resize((256,256),Image.LANCZOS).save(D+m['chip'],quality=92)
        m['tileInches']=10.24;m['noLift']=True;m['sheen']=sh[k];px=im.resize((1,1),Image.BOX).getpixel((0,0));m['hex']='#%02x%02x%02x'%px
raw=open(D+'swatches.json').read();ind=1 if raw.startswith('{\n "') else (2 if raw.startswith('{\n  "') else None)
json.dump(j,open(D+'swatches.json','w'),ensure_ascii=False,indent=ind) if ind else json.dump(j,open(D+'swatches.json','w'),ensure_ascii=False)
