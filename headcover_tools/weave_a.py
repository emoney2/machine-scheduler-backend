import numpy as np
from PIL import Image
from scipy.ndimage import gaussian_filter as G, map_coordinates, maximum_filter
S='/tmp/claude-0/s/148086320097/scratchpad/wv/'
im=np.array(Image.open(S+'photo.png')).astype(float);f=im.shape[1]/2000;ox,oy=int(290*f),int(315*f)
# crop.png px
C={'black':[(54,24),(672,46),(658,1080),(24,1072)],'brown':[(696,40),(1306,50),(1302,1086),(680,1082)],'cognac':[(1326,64),(1950,62),(1960,1112),(1326,1104)]}
hole={'black':(367,104),'brown':(1002,115),'cognac':(1638,133)}
R={}
for k,c in C.items():
    c=np.array(c,float)+[ox,oy]; w,h=630,1050   # 3 x 5 in at 210 px/in
    v,u=np.mgrid[0:h,0:w]; u=(u+4)/(w+7);v=(v+4)/(h+7)
    P=lambda i:c[0][i]*(1-u)*(1-v)+c[1][i]*u*(1-v)+c[2][i]*u*v+c[3][i]*(1-u)*v
    X,Y=P(0),P(1);a=np.stack([map_coordinates(im[...,i],[Y,X],order=1) for i in range(3)],-1)
    R[k]=(a,np.hypot(X-hole[k][0]-ox,Y-hole[k][1]-oy)<42)
if __name__=='__main__':
    for k,(a,b) in R.items():
        l=a.mean(2);l=l-G(l,60);l[b]=0;l/=G(l*l,60)**.5
        w=np.outer(np.hanning(l.shape[0]),np.hanning(l.shape[1]));N=2048
        F=np.abs(np.fft.fft2(l*w,(N,N)));fx=np.fft.fftfreq(N);F=G(F,1)
        pk=(F==maximum_filter(F,15));ys,xs=np.nonzero(pk);o=np.argsort(-F[ys,xs])
        print(k);n=0
        for i in o:
            y,x=fx[ys[i]],fx[xs[i]]
            if y<0 or (y==0 and x<0): continue
            if np.hypot(x,y)<.004: continue
            print('  f=(%.4f,%.4f) period %.0f amp %.0f'%(x,y,1/np.hypot(x,y),F[ys[i],xs[i]]));n+=1
            if n>9:break
