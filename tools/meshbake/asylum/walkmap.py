#!/usr/bin/env python3
"""Walkable-area map for big meshes (the Asylum: 532k triangles, too many for
rtx_meshbake.py's numpy lattice ray caster). Samples every triangle as
points into 6.4-unit (25 cm) cells, finds flat floor layers per cell, keeps
those with headroom and no obstacle within R cells (slopes allowed up to
the SLOPEK rise per unit), then floods from a start point with steps <= STEP.

Prototype (Dec 2026); paths under /tmp/abake. Usage:
  walkmap.py SOUP                       sample points
  walkmap.py --layers STEP SX SY FLAT SLOPEK R   e.g. 16 0 1500 0.64 1.25 1
"""
import sys
if sys.argv[1] != '--layers':
    import sys,numpy as np,numba,json
    from PIL import Image
    b=open(sys.argv[1],'rb').read()
    nmat,ntri=np.frombuffer(b,'<u4',2,8);off=16
    for _ in range(nmat):
        _,_,w,h=np.frombuffer(b,'<u4',4,off);off+=16+int(w)*int(h)*3
    t=np.frombuffer(b,np.dtype([("p","<f4",9),("uv","<f4",6),("m","<u4")]),int(ntri),off)
    P=t['p'].reshape(-1,3,3).astype(np.float64)
    cell=6.4; x0,y0,x1,y1=-1600.,-900.,1600.,2600.
    nx=int((x1-x0)/cell);ny=int((y1-y0)/cell)
    lo=P.min(1);hi=P.max(1)
    keep=(hi[:,0]>x0)&(lo[:,0]<x1)&(hi[:,1]>y0)&(lo[:,1]<y1)&(hi[:,2]>-800)
    P=P[keep];print('tris',len(P))
    @numba.njit
    def count(P,x0,y0,cell,nx,ny,step):
        out=[]
        for k in range(len(P)):
            a=P[k,0];e1=P[k,1]-a;e2=P[k,2]-a
            n=np.cross(e1,e2);ln=np.sqrt((n*n).sum())
            if ln<1e-9:continue
            nz=n[2]/ln
            l1=np.sqrt((e1*e1).sum());l2=np.sqrt((e2*e2).sum())
            s1=int(l1/step)+1;s2=int(l2/step)+1
            for p in range(s1+1):
                for q in range(s2+1):
                    u=p/s1;v=q/s2
                    if u+v>1:continue
                    x=a[0]+u*e1[0]+v*e2[0];y=a[1]+u*e1[1]+v*e2[1];z=a[2]+u*e1[2]+v*e2[2]
                    i=int((x-x0)/cell);j=int((y-y0)/cell)
                    if i<0 or j<0 or i>=nx or j>=ny:continue
                    out.append((j*nx+i,z,nz))
        return out
    pts=np.array(count(P,x0,y0,cell,nx,ny,cell*0.5));print('pts',len(pts))
    np.save('/tmp/abake/pts.npy',pts)
else:
    sys.argv=sys.argv[1:]
    import numpy as np,numba,sys
    from PIL import Image
    cell=6.4; x0,y0=-1600.,-900.; nx=500; ny=546
    pts=np.load('/tmp/abake/pts.npy')
    o=np.lexsort((pts[:,1],pts[:,0]));pts=pts[o]
    cid=pts[:,0].astype(np.int64);Z=pts[:,1].copy();NZ=np.abs(pts[:,2])
    starts=np.searchsorted(cid,np.arange(nx*ny+1))
    EYE=41.;HEAD=49.;STEP=float(sys.argv[1]) if len(sys.argv)>1 else 12.;R=int(sys.argv[6]) if len(sys.argv)>6 else 2  # obstacle radius in cells (12.8u = 0.5m)
    FLAT=float(sys.argv[4]) if len(sys.argv)>4 else 0.72
    SLOPEK=float(sys.argv[5]) if len(sys.argv)>5 else 0.9
    @numba.njit
    def layers(Z,NZ,starts,ncell):
        L=np.full((ncell,4),np.nan)
        for c in range(ncell):
            s,e=starts[c],starts[c+1]
            k=0;cur=-1e9
            # walk flat points ascending; a layer ends at a gap >8
            last=-1e9;top=-1e9
            for q in range(s,e):
                if NZ[q]<FLAT:continue
                z=Z[q]
                if z-last>8 and last>-1e8:
                    if k<4:L[c,k]=last;k+=1
                last=z
            if last>-1e8 and k<4:L[c,k]=last
        return L
    L=layers(Z,NZ,starts,nx*ny)
    @numba.njit
    def check(L,Z,starts,nx,ny):
        ok=np.zeros(L.shape,np.bool_)
        for j in range(ny):
            for i in range(nx):
                c=j*nx+i
                for k in range(4):
                    fz=L[c,k]
                    if np.isnan(fz):continue
                    good=True
                    # headroom in own cell
                    for q in range(starts[c],starts[c+1]):
                        if Z[q]>fz+2 and Z[q]<fz+HEAD:good=False;break
                    if good:
                      for dj in range(-R,R+1):
                        for di in range(-R,R+1):
                            if not good:break
                            jj=j+dj;ii=i+di
                            if jj<0 or ii<0 or jj>=ny or ii>=nx:continue
                            if di*di+dj*dj>R*R+1:continue
                            cc=jj*nx+ii
                            for q in range(starts[cc],starts[cc+1]):
                                if Z[q]>fz+STEP+np.sqrt(di*di+dj*dj)*cell*SLOPEK and Z[q]<fz+EYE:good=False;break
                    ok[c,k]=good
        return ok
    ok=check(L,Z,starts,nx,ny)
    np.savez('/tmp/abake/layers.npz',L=L,ok=ok)
    print('walkable layer cells',ok.sum())
    # flood from start
    sx,sy=float(sys.argv[2]),float(sys.argv[3])
    i0=int((sx-x0)/cell);j0=int((sy-y0)/cell);c0=j0*nx+i0
    k0=[k for k in range(4) if ok[c0,k]]
    print('start layers',L[c0],ok[c0])
    @numba.njit
    def flood(L,ok,nx,ny,c0,k0,STEP):
        seen=np.zeros(L.shape,np.bool_);st=[(c0,k0)];seen[c0,k0]=True
        while len(st):
            c,k=st.pop();j=c//nx;i=c%nx;z=L[c,k]
            for dj,di in ((0,1),(0,-1),(1,0),(-1,0)):
                jj=j+dj;ii=i+di
                if jj<0 or ii<0 or jj>=ny or ii>=nx:continue
                cc=jj*nx+ii
                for kk in range(4):
                    if ok[cc,kk] and not seen[cc,kk] and abs(L[cc,kk]-z)<=STEP:
                        seen[cc,kk]=True;st.append((cc,kk))
        return seen
    seen=flood(L,ok,nx,ny,c0,k0[-1],STEP)
    print('reachable cells',seen.sum(),'area m2',seen.sum()*(cell/25.6)**2)
    fz=np.where(seen,L,-1e9).max(1).reshape(ny,nx);reach=seen.any(1).reshape(ny,nx)
    np.savez('/tmp/abake/reach.npz',fz=fz,reach=reach)
    top=np.load('/tmp/abake/top6.npz');T=top['Z'];g=np.clip((T+300)/800,0,1)
    img=np.stack([g*200]*3,-1).astype(np.uint8)
    zz=fz[reach];h=np.clip((zz-zz.min())/(zz.max()-zz.min()+1e-9),0,1)
    img[reach]=np.stack([60+h*195,200-h*100,255-h*200],1).astype(np.uint8)
    img[j0-2:j0+3,i0-2:i0+3]=(255,0,0)
    Image.fromarray(img[::-1]).resize((nx*2,ny*2),Image.NEAREST).save('/tmp/abake/reach.png')
    print('z range',zz.min(),zz.max())
