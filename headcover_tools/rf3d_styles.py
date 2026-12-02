"""Layer styles in the 3Draw (the fur rim around the closed flap, the zipper tape's colour overlay) can't be read from
the PSD; take them from Justin's own composite where our render differs: fur-grey -> fur.png (recoloured with the chosen
fur), near-black -> overlay.png."""
import sys, json, numpy as np
from PIL import Image
from scipy import ndimage as nd
sys.path.insert(0,'/tmp'); import pyproof
d,flat,comp=sys.argv[1:4]
P=pyproof.load(d)
# the white backdrop layer sits under FUR in the 3Draw: don't let it cover the fur
F0=P['fur']; x,y,w,h=F0['bbox']; fa=np.zeros((P['h'],P['w']),np.uint8); fa[y:y+h,x:x+w]=np.asarray(Image.open(d+'/fur.png').convert('RGBA'))[...,3]
ov0=np.asarray(Image.open(d+'/overlay.png').convert('RGBA')).copy(); wb=(ov0[...,:3].min(-1)>238)&(fa>0); ov0[wb,3]=0; Image.fromarray(ov0).save(d+'/overlay.png')
print('backdrop px cleared',int(wb.sum()))
r=np.asarray(pyproof.render(d,P,Image.open(flat)),int); c=np.asarray(Image.open(comp).convert('RGB'),int)
diff=np.abs(r-c).mean(-1); sat=c.max(-1)-c.min(-1); lum=c.mean(-1)
labels=np.zeros(diff.shape,bool); labels[:150,:]=True; labels[920:,:]=True     # title, logo, view names: already in the overlay
m=(diff>22)&(sat<14)&~labels
m=nd.binary_opening(m,iterations=1)
fur=m&(lum>85); dark=((diff>6)&(sat<10)&(lum<60)&~labels)
print('fur px',int(fur.sum()),'dark px',int(dark.sum()))
F=P['fur']; x,y,w,h=F['bbox']; fp=np.asarray(Image.open(d+'/fur.png').convert('RGBA')).copy()
full=np.zeros((P['h'],P['w'],4),np.uint8); full[y:y+h,x:x+w]=fp
full[fur,:3]=c[fur]; full[fur,3]=255
ys,xs=np.where(full[...,3]>0); y0,y1,x0,x1=ys.min(),ys.max()+1,xs.min(),xs.max()+1
Image.fromarray(full[y0:y1,x0:x1]).save(d+'/fur.png'); F['bbox']=[int(x0),int(y0),int(x1-x0),int(y1-y0)]
ov=np.asarray(Image.open(d+'/overlay.png').convert('RGBA')).copy(); ov[dark,:3]=c[dark]; ov[dark,3]=255
Image.fromarray(ov).save(d+'/overlay.png')
json.dump({k:v for k,v in P.items()} | {'views':[{k:v[k] for k in ('name','bbox','base','uv')} for v in P['views']]},open(d+'/proof.json','w'),indent=1)
