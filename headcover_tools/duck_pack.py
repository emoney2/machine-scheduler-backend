# Duck camo tile packed from the DF3 print's own whole shapes (turned/flipped freely, never resized), held at the print's
# own spacing (gap between shapes ~ the print's), colour balanced, repeating with no cut edges.
import numpy as np, sys, os
from scipy import ndimage as nd
from PIL import Image, ImageDraw
SC='/home/claude/stockcamo/'
lab=np.load(SC+'df3_lab_filled.npy').astype(np.int64); pal=np.load(SC+'df3_pal.npy').astype(np.uint8)
H,W,GAP=[int(v) for v in sys.argv[1:4]]; BAD=set(int(v) for v in sys.argv[4].split(',') if v) if len(sys.argv)>4 else set()
src=open('/home/claude/build/duck_tile2.py').read(); exec(src[src.index('def straight'):src.index('# library')])
lib=[]
for col in (1,2,3):
    cc,n=nd.label(lab==col)
    for i,sl in enumerate(nd.find_objects(cc),1):
        m=cc[sl]==i; a=int(m.sum())
        if a<6000 or max(m.shape)>420 or sl[0].start==0 or sl[1].start==0 or sl[0].stop==lab.shape[0] or sl[1].stop==lab.shape[1]: continue
        if thin(m) or straight(m): continue
        lib.append((m,col,a))
print('library',len(lib))
if '--sheet' in sys.argv:
    S=Image.new('RGB',(8*170,((len(lib)+7)//8)*170),'white'); d=ImageDraw.Draw(S)
    for k,(m,c,a) in enumerate(lib):
        im=Image.fromarray(np.where(m[...,None],pal[c],pal[0]).astype(np.uint8)); im.thumbnail((150,150)); S.paste(im,((k%8)*170,(k//8)*170+14)); d.text(((k%8)*170,(k//8)*170),str(k),fill='red')
    S.save('/tmp/lib2.png'); sys.exit()
lib=[l for k,l in enumerate(lib) if k not in BAD]
var=[]
for k,(m,c,a) in enumerate(lib):
    for r in range(4):
        mm=np.rot90(m,r)
        var.append((k,np.ascontiguousarray(mm),c,a)); var.append((k,np.ascontiguousarray(mm[:,::-1]),c,a))
occ=np.zeros((H,W),np.int64); F=lambda a_: np.fft.rfft2(a_.astype(np.float32)); uses={}; rng=np.random.default_rng(int(os.environ.get('SEED','1')))
blocked=np.zeros((H,W),bool); TARGET=float(os.environ.get('TAN','0.37'))
for it in range(400):
    if (occ==0).mean()<=TARGET: break
    free=np.tile((occ==0)&~blocked,(3,3)); dt=nd.distance_transform_edt(free)[H:2*H,W:2*W]
    if dt.max()<GAP*float(os.environ.get('STOP','1.0')): break
    cy,cx=np.unravel_index(dt.argmax(),dt.shape)
    occD=nd.binary_dilation(np.tile(occ>0,(3,3)),iterations=GAP)[H:2*H,W:2*W]; FO=F(occD)
    occN=nd.binary_dilation(np.tile(occ>0,(3,3)),iterations=GAP+10)[H:2*H,W:2*W]&~occD; FN=F(occN)
    cnt=np.bincount(occ.ravel(),minlength=4)[1:4]; need={c:i for i,c in enumerate(np.argsort(cnt+rng.integers(0,2000,3))+1)}
    order=sorted(range(len(var)),key=lambda j:(uses.get(var[j][0],0), need[var[j][2]], -var[j][3]+rng.integers(0,8000)))
    best=None
    for j in order[:120]:
        k,m,c,a=var[j]; h,w=m.shape
        if h>=H or w>=W: continue
        P=np.zeros((H,W),np.float32); P[:h,:w]=m
        hit=np.fft.irfft2(FO*np.conj(F(P)),s=(H,W)); cand=np.argwhere(hit<0.5)
        if not len(cand): continue
        ys=(cy-cand[:,0])%H; xs=(cx-cand[:,1])%W; g=(ys<h)&(xs<w); g[g]&=m[ys[g],xs[g]]
        if g.any():
            cc_=cand[g]; touch=np.fft.irfft2(FN*np.conj(F(P)),s=(H,W))[cc_[:,0],cc_[:,1]]
            sc=touch/ (a**0.5)
            i=np.argmax(sc)
            if best is None or sc[i]>best[3]: best=(j,cc_[i][0],cc_[i][1],sc[i])
            tried=locals().get('tried',0)+1
            if tried>=int(os.environ.get('TRY','12')): tried=0; break
    if best is None: blocked[max(0,cy-GAP):cy+GAP,max(0,cx-GAP):cx+GAP]=True; continue
    tried=0; j,y,x,_=best; k,m,c,a=var[j]; uses[k]=uses.get(k,0)+1
    h,w=m.shape; yy=np.arange(y,y+h)%H; xx=np.arange(x,x+w)%W; sub=occ[np.ix_(yy,xx)]; sub[m]=c; occ[np.ix_(yy,xx)]=sub
print('placed',sum(uses.values()),'tan %.2f'%(occ==0).mean(),'colours',(np.bincount(occ.ravel(),minlength=4)/occ.size).round(2))
np.save(os.environ.get('OUT','/tmp/duckP.npy'),occ.astype(np.int8))
orig=pal[lab[1130:1780,1270:2150]]; tile=pal[np.tile(occ,(2,2))]; s=0.3
a_=Image.fromarray(orig).resize((int(orig.shape[1]*s),int(orig.shape[0]*s))); b_=Image.fromarray(tile).resize((int(2*W*s),int(2*H*s)))
c_=Image.new('RGB',(a_.width+b_.width+20,max(a_.height,b_.height)),'white'); c_.paste(a_,(0,0)); c_.paste(b_,(a_.width+20,0)); c_.save(os.environ.get('PNG','/tmp/duck_vs_orig.png'))
