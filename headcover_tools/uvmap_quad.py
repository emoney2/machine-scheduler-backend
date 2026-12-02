"""UV map of one 3Draw smart object: its warp (custom or quilt mesh) and then its full free/perspective transform
(the nonAffineTransform quad), the way Photoshop places it. Handles rotated and perspective placements."""
import numpy as np
from .warp import getwarp
from . import psddesc as desc
def bern(t): return np.stack([(1-t)**3,3*t*(1-t)**2,3*t*t*(1-t),t**3],-1)
def quadH(q):
    src=[(0,0),(1,0),(1,1),(0,1)]; dst=[(q[0],q[1]),(q[2],q[3]),(q[4],q[5]),(q[6],q[7])]; A=[]
    for (x,y),(u,v) in zip(src,dst): A+=[[x,y,1,0,0,0,-u*x,-u*y,-u],[0,0,0,x,y,1,-v*x,-v*y,-v]]
    return np.linalg.svd(np.array(A,float))[2][-1].reshape(3,3)
def todoc(Hq,s,t):
    X=Hq[0,0]*s+Hq[0,1]*t+Hq[0,2]; Y=Hq[1,0]*s+Hq[1,1]*t+Hq[1,2]; Z=Hq[2,0]*s+Hq[2,1]*t+Hq[2,2]; return X/Z,Y/Z
def map_layer(so, W, H, outW, outH, ss=3):
    d=desc.sole(so); uv=np.full((outH,outW,2),np.nan,np.float32)
    Hq=quadH(d['Trnf'])   # Trnf, not nonAffineTransform: matched his 3Draw on every view
    custom=any(isinstance(d.get(k),dict) and d[k].get('warpStyle',('',''))[1]=='warpCustom' for k in ('quiltWarp','warp'))
    def splat(ox,oy,su,sv):
        ix=np.floor(ox).astype(int); iy=np.floor(oy).astype(int); m=(ix>=0)&(ix<outW)&(iy>=0)&(iy<outH)&np.isfinite(ox)&np.isfinite(oy)
        uv[iy[m],ix[m],0]=su[m]; uv[iy[m],ix[m],1]=sv[m]
    # sampling density: enough that each output pixel gets hit
    xs=[d['Trnf'][i] for i in (0,2,4,6)]; ys=[d['Trnf'][i] for i in (1,3,5,7)]
    span=max(max(xs)-min(xs),max(ys)-min(ys))
    if not custom:
        n=int(span*ss)+2; s=np.linspace(0,1,n); S,T=np.meshgrid(s,np.linspace(0,1,n))
        ox,oy=todoc(Hq,S,T); splat(ox,oy,S*W,T*H); return uv
    t=getwarp(so); rows,cols=int(t['rows']),int(t['cols']); sx,sy=t['sx'],t['sy']
    P=np.stack([np.array(t['h']),np.array(t['v'])],-1).reshape(rows,cols,2)
    mx0,mx1=sx[0],sx[-1]; my0,my1=sy[0],sy[-1]
    P[...,0]=(P[...,0]-mx0)/(mx1-mx0)*W; P[...,1]=(P[...,1]-my0)/(my1-my0)*H
    S_x=[(x-mx0)/(mx1-mx0)*W for x in sx]; S_y=[(y-my0)/(my1-my0)*H for y in sy]
    bx0,by0=P.reshape(-1,2).min(0); bx1,by1=P.reshape(-1,2).max(0)
    npx=(cols-1)//3; npy=(rows-1)//3
    for pj in range(npy):
        for pi in range(npx):
            C=P[3*pj:3*pj+4,3*pi:3*pi+4]
            pw=span*max(S_x[pi+1]-S_x[pi],1)/W; ph=span*max(S_y[pj+1]-S_y[pj],1)/H
            nu=int(pw*ss*1.6)+8; nv=int(ph*ss*1.6)+8
            u=np.linspace(0,1,nu); v=np.linspace(0,1,nv)
            out=np.einsum('vj,ui,jic->vuc',bern(v),bern(u),C)
            ox,oy=todoc(Hq,(out[...,0]-bx0)/(bx1-bx0),(out[...,1]-by0)/(by1-by0))
            su=np.broadcast_to(S_x[pi]+u[None,:]*(S_x[pi+1]-S_x[pi]),ox.shape); sv=np.broadcast_to(S_y[pj]+v[:,None]*(S_y[pj+1]-S_y[pj]),oy.shape)
            splat(ox,oy,su,sv)
    return uv
