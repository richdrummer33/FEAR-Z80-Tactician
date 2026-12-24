"""R, L and C of the display's clock and data traces at three stackups. The board is 1.0 mm
thick in Seeed's 3D model; how that divides is not published, so these are common ways.
python display_lines.py DIR, after design_nets.py. Capacitance reads 2 to 4% high."""
import os,pickle,sys,json,math,time,numpy as np
from concurrent.futures import ProcessPoolExecutor
from shapely.geometry import LineString,Point,box
from shapely.strtree import STRtree
from section import section,E0
PATH={'SCK':(388,[(38.53,20.87),(39.03,20.36),(40.16,20.36),(42.11,22.31),(44.58,22.31),(50.24,27.96),(50.24,35.65),(49.65,36.23),(47.67,36.23),(47.23,36.68),(47.23,39.6),(47.8,40.17)]),
 'MOSI':(384,[(39.61,18.2),(39.23,18.58),(39.23,19.6),(39.45,19.82),(40.38,19.82),(42.33,21.77),(44.8,21.77),(50.77,27.74),(50.77,36.56),(49.83,37.5),(47.81,37.5)])}
SIG={388:'SCK',384:'MOSI',386:'DC',385:'CS',383:'MISO'}
# h34 prepreg L3-L4, h23 core, copper, er, etch (width change)
STACK={'low C':(.24,.415,.0175,4.0,-.018),'middle':(.2,.495,.0175,4.4,0),'high C':(.10,.66,.035,4.7,.018)}
POWER=('GND','VCC','LCDVCC','USB_5V','RPI_5V','RPI_3V3')
def cut(e,cx,cy,ux,uy,half=3.0):
    """copper of layer e along the normal at (cx,cy): offsets and nets"""
    l=LineString([(cx-ux*half,cy-uy*half),(cx+ux*half,cy+uy*half)]);out=[]
    for i in T[e].query(l):
        g=L[e][0][i].intersection(l)
        for s in (g.geoms if hasattr(g,'geoms') else [g]):
            if s.geom_type=='LineString' and s.length>1e-4:
                o=sorted((x-cx)*ux+(y-cy)*uy for x,y in s.coords);out.append((o[0],o[-1],net[e][i]))
    return out
def init(d):
    global L,net,T,WIDE,NAMES
    L,net,_=pickle.load(open(os.path.join(d,'nets.pkl'),'rb'));T={e:STRtree(L[e][0]) for e in('GL3','GBL')}
    NAMES=pickle.load(open(os.path.join(d,'names.pkl'),'rb'))
    WIDE={n for n in NAMES if NAMES[n][0].startswith(POWER)}     # ground and supplies
    for k,want in {388:'LCD_SCK',384:'LCD_MOSI',386:'LCD_D/C',385:'LCD_CS',383:'LCD_MISO'}.items(): assert NAMES[k][0]==want,(k,NAMES[k])
def job(a,full=False):
    """One slice: line, distance along it, stackup. Conductors: 1 this line, 3 ground or supply on the bottom,
    4 the same on the line's own layer, 10 up the other display lines, 20 up any other signal."""
    name,s,n=a;me,pts=PATH[name];l=LineString(pts)
    p=l.interpolate(s);q0=l.interpolate(max(0,s-.01));q1=l.interpolate(min(l.length,s+.01))
    d=math.hypot(q1.x-q0.x,q1.y-q0.y);nx,ny=-(q1.y-q0.y)/d,(q1.x-q0.x)/d
    h34,h23,t,er,etch=STACK[n]
    other={}
    code=lambda k,w=4:1 if k==me else 10+list(SIG).index(k) if k in SIG else w if k in WIDE else other.setdefault(k,20+len(other))
    c3=[(a-etch/2,b+etch/2,code(k)) for a,b,k in cut('GL3',p.x,p.y,nx,ny)];c4=[(a,b,code(k,3)) for a,b,k in cut('GBL',p.x,p.y,nx,ny)]
    if full: return (p.x,p.y,nx,ny),section(c3,c4,h34,h23,t,er,.089,full=True)
    q,a=section(c3,c4,h34,h23,t,er,.089)
    under=any(a<0<b for a,b,_ in c4)
    return name,n,s,q[1]*E0,a[1]*E0,{list(SIG)[k-10]:-v*E0 for k,v in q.items() if 10<=k<20},under
if __name__=='__main__':
    t0=time.time();jobs=[]
    for name,(me,pts) in PATH.items():
        l=LineString(pts);k=int(l.length/.5)
        jobs+=[(name,(i+.5)*l.length/k,n) for n in STACK for i in range(k)]
    with ProcessPoolExecutor(8,initializer=init,initargs=(sys.argv[1],)) as ex: r=list(ex.map(job,jobs,chunksize=4))
    out={}
    for name,(me,pts) in PATH.items():
        ln=LineString(pts).length
        for n,(h34,h23,t,er,etch) in STACK.items():
            z=[q for q in r if q[0]==name and q[1]==n];C=np.array([q[3] for q in z]);A=np.array([q[4] for q in z]);Lp=8.854e-12*4e-7*math.pi/A
            tot=C.mean()*ln*1e-3;ind=Lp.mean()*ln*1e-3;R=1.72e-8*ln*1e-3/((.089+etch)*1e-3*t*1e-3)
            cc={SIG[k]:round(np.mean([q[5].get(k,0) for q in z])*ln*1e-3*1e12,2) for k in SIG if k!=me}
            out[name+' '+n]=dict(C_pF=tot*1e12,L_nH=ind*1e9,R=R,Z0=float(np.sqrt(Lp/C).mean()),Zmin=float(np.sqrt(Lp/C).min()),Zmax=float(np.sqrt(Lp/C).max()),delay_ps=float(np.sqrt(Lp*C).mean()*ln*1e9),coupling_pF=cc)
            print(name,n,'%.1f mm'%ln,{k:(round(v,2) if not isinstance(v,dict) else v) for k,v in out[name+' '+n].items()})
        z=[q for q in r if q[0]==name and q[1]=='middle'];print('  copper directly below for %.0f%% of the way'%(100*np.mean([q[6] for q in z])))
    json.dump(out,open(os.path.join(sys.argv[1],'rlc.json'),'w'));print('%.0f s'%(time.time()-t0))
