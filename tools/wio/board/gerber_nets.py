"""Seeed's Gerbers and drill file to connected copper, one net number an island. No names:
those come from the schematic. python gerber_nets.py DIR, with DIR/w.GTL, .GL2, .GL3, .GBL, .TXT from
github.com/Seeed-Studio/OSHW-WioTerminal, "02 Gerber Files". Writes DIR/nets.pkl."""
import re,math,pickle,sys
from shapely.geometry import LineString,Point,Polygon,box
from shapely.ops import unary_union
from shapely.strtree import STRtree
M=25.4
def load(fn):
    s=open(fn,errors='replace').read()
    ap={int(a):(b,[float(x)*M for x in c.split('X')]) for a,b,c in re.findall(r'%ADD(\d+)(\w+),([^*]*)\*%',s) if b in 'CR'}
    s=re.sub(r'%[^%]*%','',s)
    x=y=0;D=None;shapes=[];fl=[];reg=False;pts=[];lines=[];path=[]
    def flush():
        nonlocal path
        if len(path)>1:
            shapes.append(LineString(path).buffer(max(ap[D][1][0],.002)/2,quad_segs=4)); lines.append((ap[D][1][0],list(path)))
        path=[]
    op=2
    for t in s.split('*'):
        t=t.strip()
        if t=='G36': flush();reg=True;pts=[];continue
        if t=='G37':
            if len(pts)>2: shapes.append(Polygon(pts).buffer(0))
            reg=False;continue
        m=re.fullmatch(r'(?:G54)?D(\d+)',t)
        if m and int(m[1])>9: flush();D=int(m[1]);continue
        m=re.fullmatch(r'(?:G0?[123])?(?:X(-?\d+))?(?:Y(-?\d+))?(?:D0?([123]))?',t)
        if not m or not t: continue
        nx=int(m[1])/1e4*M if m[1] else x; ny=int(m[2])/1e4*M if m[2] else y
        op=int(m[3]) if m[3] else op
        if reg:
            if op==2 and len(pts)>2: shapes.append(Polygon(pts).buffer(0)); pts=[]
            pts.append((nx,ny))
        elif op==1:
            if not path: path=[(x,y)]
            path.append((nx,ny))
        elif op==2: flush()
        elif op==3:
            flush();k,a=ap.get(D,(None,None))
            if k=='R' and len(a)>1: g=box(nx-a[0]/2,ny-a[1]/2,nx+a[0]/2,ny+a[1]/2)
            elif k: g=Point(nx,ny).buffer(a[0]/2,quad_segs=6)
            else: g=None
            if g is not None: shapes.append(g);fl.append((k,tuple(round(q,3) for q in a),nx,ny))
        x,y=nx,ny
    flush()
    return shapes,fl,lines
if __name__=='__main__':
    P=sys.argv[1];L={}
    for e in ('GTL','GL2','GL3','GBL'):
        sh,fl,li=load(P+'/w.'+e); u=unary_union(sh)
        polys=list(u.geoms) if hasattr(u,'geoms') else [u]
        L[e]=(polys,fl,li); big=sorted((p.area for p in polys),reverse=True)[:4]
        print(e,len(sh),'shapes',len(fl),'flashes',len(polys),'islands, biggest mm2',[round(b) for b in big])
    dr=[];d=0;dia={}
    for l in open(P+'/w.TXT',errors='replace'):
        m=re.match(r'T(\d+)C([\d.]+)',l)
        if m: dia[int(m[1])]=float(m[2])*M;continue
        m=re.match(r'T(\d+)\s*$',l)
        if m: d=dia.get(int(m[1]),0)
        m=re.match(r'X(-?\d+)Y(-?\d+)',l)
        if m: dr.append((int(m[1])/1e4*M,int(m[2])/1e4*M,d))
    print(len(dr),'drills')
    # which nets: islands joined by drills
    ids={};par=[]
    def new(): par.append(len(par));return par[-1]
    def f(a):
        while par[a]!=a: par[a]=par[par[a]];a=par[a]
        return a
    T={}
    for e in L:
        ids[e]=[new() for _ in L[e][0]];T[e]=STRtree(L[e][0])
    via=[]
    for x,y,d in dr:
        c=Point(x,y).buffer(d/2+.03);h=[]
        for e in L:
            for i in T[e].query(c):
                if L[e][0][i].intersects(c): h.append(ids[e][i])
        for a in h[1:]: par[f(a)]=f(h[0])
        via.append((x,y,d,h[0] if h else None))
    net={e:[f(i) for i in ids[e]] for e in L}
    via=[(x,y,d,f(h) if h is not None else None) for x,y,d,h in via]
    pickle.dump((L,net,via),open(P+'/nets.pkl','wb'))
    from collections import Counter
    c=Counter(fl[:2] for fl in L['GTL'][1]);print(c.most_common(25))
