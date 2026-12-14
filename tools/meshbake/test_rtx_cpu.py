"""CPU regression of Python integration only; NOT a GPU or real DOOM benchmark.
Usage: python test_rtx_cpu.py PATH_TO_PANO_TRACE_EXE
"""
import sys, tempfile, struct
from pathlib import Path
import numpy as np
import torch
import rtx_trace as rt
import torch_trace as old
from rtx_ab import compare, pixel_metrics

def make_soup(path):
    # Two textured triangles on a plane facing the camera. Not DOOM assets.
    tex=bytes([160,80,40, 30,190,60, 50,20,220, 220,200,50])
    tris=[([8,-10,-10,8,10,-10,8,10,10],[0,0,1,0,1,1]),([8,-10,-10,8,10,10,8,-10,10],[0,0,1,1,0,1])]
    with path.open('wb') as f:
        f.write(b'PSOUP1\0\0'+struct.pack('<II',1,len(tris)))
        f.write(struct.pack('<fIII',.8,0,2,2)+tex)
        for xyz,uv in tris: f.write(struct.pack('<15fI',*xyz,*uv,0))

class RefScene:
    def __init__(self,t): self.t=t
    def trace(self,o,d,tmin=0.001):
        # Independent candidate enumeration; old numerical intersection kernel.
        ts=[]; us=[]; vs=[]
        for i in range(self.t.ntri):
            idx=torch.full((len(d),),i,dtype=torch.long,device=d.device)
            t,u,v=self.t._isect(o,d,idx); t=torch.where(t>=tmin,t,torch.inf)
            ts.append(t); us.append(u); vs.append(v)
        t,k=torch.stack(ts).min(0); j=torch.arange(len(d)); hit=torch.isfinite(t)
        u=torch.where(hit,torch.stack(us)[k,j],0.); v=torch.where(hit,torch.stack(vs)[k,j],0.)
        return torch.where(hit,k,-1).int(),torch.stack((t,u,v),1)

def main():
    tracer=str(Path(sys.argv[1]).resolve())
    torch.set_num_threads(2)
    with tempfile.TemporaryDirectory() as td:
        p=Path(td); soup=p/'fixture.soup'; make_soup(soup)
        args=['-lcache','4','-ss','2','-mip','0','-bloom','0.4,16,1.0,0.7,0.2','-shaft','-12,-12,12,12,-12,12,4,1,0']
        opts=dict(W=16,H=12,headings=4,device='cpu',c_tracer=tracer)
        ref=old.TorchTracer(str(soup),args,8,**opts)
        new=rt.TorchTracer(str(soup),args,8,**opts,backend='torch')
        for xyz in ((0,0,0),(0,1,1),(-1,2,0)):
            a=ref.node(*xyz); b=new.node(*xyz)
            torch.testing.assert_close(a,b,rtol=0,atol=0)
            o=torch.tensor(xyz,dtype=torch.float32); d=new.directions(); tri=new._visible(o)
            sel=tri>=0; tuv=torch.zeros((len(d),3)); tuv[:,0]=torch.inf
            tuv[sel]=torch.stack(new._isect(o,d[sel],tri[sel]),1)
            torch.testing.assert_close(new.render_hits(o,d,tri,tuv),a,rtol=0,atol=0)
        print('PASS: old renderer == new torch backend == precomputed hit shader (3 nodes, 12 headings, shaft+bloom+mip).')
        new._rt_scene=RefScene(new); new.backend='optix'
        nodes=[(0,0,0,0),(1,0,1,1),(2,-1,2,0)]
        assert compare(new,nodes,0,p/'ab',3,4)
        assert new.NH==4
        assert pixel_metrics(np.zeros((2,2,3),np.uint8),np.ones((2,2,3),np.uint8))['mae']==1
        print('PASS: A/B report, difference sheets, fake RT routing, heading restoration.')
if __name__=='__main__': main()
