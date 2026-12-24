"""Cross-section extraction along a trace: C, L per length and coupling, 2D Laplace with the real copper."""
import pickle,sys,math,time,numpy as np
from concurrent.futures import ProcessPoolExecutor
from shapely.geometry import LineString,Point
from shapely.strtree import STRtree
import scipy.sparse as sp
from scipy.sparse.linalg import splu
E0=8.854e-12
def grid(marks,lo,hi,fine,coarse,centre):
    """lines through all marks, step growing away from centre"""
    g=[]
    m=sorted({round(x,5) for x in marks if lo<=x<=hi}|{lo,hi})
    out=[m[0]]
    for a,b in zip(m,m[1:]):
        if b-a<1e-4: continue
        x=a
        n=0
        while x<b-1e-9:
            d=min(abs(x-c) if not(c[0]<=x<=c[1]) else 0 for c in [centre]) if not isinstance(centre,tuple) else max(0,centre[0]-x,x-centre[1])
            s=min(coarse,fine+d*.25); n+=1; x+=s
        out+=list(np.linspace(a,b,max(n,1)+1)[1:])
    return np.array(out)
def solve(xs,ys,er,cond,full=False,idle=False):
    """er(cell) [ny-1,nx-1]; cond [ny,nx] -1 free else conductor id. returns charge/eps0 per conductor with cond 1 at 1 V.
    idle: conductors from 10 up float with no charge of their own, else they sit at 0 V"""
    ny,nx=len(ys),len(xs);dx=np.diff(xs);dy=np.diff(ys);N=nx*ny;id=np.arange(N).reshape(ny,nx)
    pad=np.zeros((ny+1,nx+1));pad[1:-1,1:-1]=er
    hx=np.concatenate([[0],dx,[0]]);hy=np.concatenate([[0],dy,[0]])
    gx=(pad[:-1,1:-1]*hy[:-1,None]+pad[1:,1:-1]*hy[1:,None])/2/dx[None]
    gy=(pad[1:-1,:-1]*hx[None,:-1]+pad[1:-1,1:]*hx[None,1:])/2/dy[:,None]
    i=np.concatenate([id[:,:-1].ravel(),id[:-1].ravel()]);j=np.concatenate([id[:,1:].ravel(),id[1:].ravel()]);g=np.concatenate([gx.ravel(),gy.ravel()])
    A=sp.csr_matrix((np.concatenate([-g,-g,g,g]),(np.concatenate([i,j,i,j]),np.concatenate([j,i,i,j]))),(N,N))
    c=cond.ravel();free=np.nonzero(c<0)[0];fix=np.nonzero(c>=0)[0];ids=[1]+[k for k in np.unique(c) if k>=10 and idle]
    V=np.stack([(c==k)*1. for k in ids],1)
    V[free]=splu(A[free][:,free].tocsc()).solve(-(A[free][:,fix]@V[fix]))
    q=A@V;u=np.ones(1)
    if len(ids)>1:
        M=np.stack([q[c==k].sum(0) for k in ids[1:]]);u=np.r_[1,-np.linalg.solve(M[:,1:],M[:,0])]
    V,q=V@u,q@u
    r={k:q[c==k].sum() for k in np.unique(c) if k>=0}
    return (r,V.reshape(ny,nx),q.reshape(ny,nx)) if full else r
def section(cop3,cop4,h34,h23,t,er,trace,half=3.0,mask=.02,full=False):
    """y: 0 bottom of L4 copper; cop: list of (a,b,id). L2 plane on top is id 0, a far lid under the board 2.
    First the capacitance: every id but 1 at 0 V, as quiet drivers hold them. Then, without
    dielectric, the inductance (L = mu0 eps0 / that capacitance): ids from 10 up are other signals, whose far
    ends are all but open, so they carry no return current; planes and poured copper do."""
    t4=.035;y4,y3=t4,t4+h34;y2=y3+t+h23
    marks=[-half,half]+[v for c in cop3+cop4 for v in c[:2] if -half<v<half]
    xs=grid(marks,-half,half,trace/16,.12,(-trace,trace))
    ys=grid([-1.0,0,t4,y3,y3+t,y2],-1.0,y2,trace/14,.06,(y3-trace/2,y3+t+trace/2))
    cx=(xs[1:]+xs[:-1])/2;cy=(ys[1:]+ys[:-1])/2
    e=np.where(cy>t4,er,np.where(cy>-mask,3.5,1.0))[:,None]*np.ones(len(cx))
    cond=-np.ones((len(ys),len(xs)),int);cond[-1]=0;cond[0]=2
    z=1e-6
    for cop,a,b in ((cop3,y3,y3+t),(cop4,0,t4)):
        for p,q,k in cop:
            cond[np.ix_((ys>=a-z)&(ys<=b+z),(xs>=p-z)&(xs<=q+z))]=k
    if full: return xs,ys,cond,solve(xs,ys,e,cond,True),solve(xs,ys,np.ones_like(e),cond,True,True)
    d=solve(xs,ys,e,cond);a=solve(xs,ys,np.ones_like(e),cond,idle=True)
    return d,a
if __name__=='__main__':
    # check: a stripline, thin strip midway between planes, against the closed form
    w,b,er=.2,.5,4.4
    def strip():
        xs=grid([-3,-w/2,w/2,3],-3,3,.006,.1,(-w,w));ys=grid([0,b/2,b],0,b,.006,.05,(b/2-.02,b/2+.02))
        c=-np.ones((len(ys),len(xs)),int);c[0]=c[-1]=0;c[np.ix_(abs(ys-b/2)<1e-6,abs(xs)<=w/2+1e-6)]=1
        return solve(xs,ys,np.full((len(ys)-1,len(xs)-1),er),c)[1]*E0
    from scipy.special import ellipk
    k=1/math.cosh(math.pi*w/2/b);z0=30*math.pi/math.sqrt(er)*ellipk(k*k)/ellipk(1-k*k)
    z=math.sqrt(er)/(299792458*strip());print('stripline check: solver %.2f ohm, exact %.2f'%(z,z0))
