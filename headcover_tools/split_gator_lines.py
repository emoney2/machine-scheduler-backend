import sys;sys.path.insert(0,'/tmp/claude-0/s/148086320097/scratchpad')
from gator import *
from scipy.ndimage import label,zoom,distance_transform_edt,binary_closing,binary_dilation
from skimage.morphology import skeletonize
PD=100; pad=lambda a:np.pad(a,PD,mode='wrap'); un=lambda a:a[PD:-PD,PD:-PD]
def ridge(a,ss):   # how line-like and dark a spot is, any direction
    out=0
    for s in ss:
        xx=gaussian_filter(a,s,order=(0,2),mode='wrap');yy=gaussian_filter(a,s,order=(2,0),mode='wrap');xy=gaussian_filter(a,s,order=(1,1),mode='wrap')
        out=np.maximum(out,s*s*((xx+yy)/2+np.sqrt(((xx-yy)/2)**2+xy**2)))
    return out
r1=ridge(SC,(1.5,2.5)); r2=ridge(flat,(1.6,2.4)); r1/=np.percentile(r1,97); r2/=np.percentile(r2,97)
b=r1*.75+r2*.55; zn=ridge(SC,(1.2,1.8)); zn/=np.percentile(zn[ZONE>.9],90)
def lines(v,hi,lo,minpx):
    l,n=label(pad(v>lo),np.ones((3,3))); k=np.zeros(n+1,bool); k[np.unique(l[pad(v)>hi])]=1;k[0]=0; m=k[l]
    sk=skeletonize(binary_closing(m,np.ones((3,3)),iterations=2)); l,n=label(sk,np.ones((3,3))); c=np.bincount(l.ravel());c[0]=0; return un((c>minpx)[l])
belly=lines(b,.75,.30,38)&(ZONE<.5); zone=lines(zn,.6,.25,60)&(ZONE>=.5)
if __name__=='__main__':
    f=np.stack([128+flat*40]*3,-1); f2=f.copy(); f2[binary_dilation(belly)]=[255,60,60]; f2[zone]=[80,220,60]
    Image.fromarray(np.clip(np.concatenate([f,f2],1),0,255).astype(np.uint8)).save(S+'sp/m.png')
