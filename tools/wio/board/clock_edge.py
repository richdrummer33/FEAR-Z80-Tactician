"""The clock's edge at the display: pin, trace, 33 ohm, 10 pF, display input (10 pF, a guess).
python clock_edge.py DIR, after display_lines.py."""
import os,sys,json,numpy as np
from scipy.linalg import expm
def run(Rd,ctr,ltr,rtr,f,cin,ccap=10.,n=8,wave=False):
    """driver R - 8-section trace - 33R - cap + display. pF nH ohm ns. returns 10-90 rise, and at f: high, low level, ns/half above .7 and below .3"""
    C=np.r_[np.full(n,ctr/n),ccap+cin];C[0]+=1;C[n-1]+=.7        # vias, pads
    m=n+1;N=m+n;A=np.zeros((N,N));B=np.zeros(N)              # V0..Vn, I0..I(n-1): I(n-1) is unused
    k=n-1;N=m+k;A=np.zeros((N,N));B=np.zeros(N);l,rr=ltr/k,rtr/k
    p=1e-3 # pF*ohm -> ns
    A[0,0]-=1/(Rd*C[0]*p);B[0]=1/(Rd*C[0]*p)
    for i in range(k):
        A[i,m+i]-=1/(C[i]*p);A[i+1,m+i]+=1/(C[i+1]*p)
        A[m+i,i]+=1/l;A[m+i,i+1]-=1/l;A[m+i,m+i]-=rr/l
    A[n-1,n-1]-=1/(33*C[n-1]*p);A[n-1,n]+=1/(33*C[n-1]*p);A[n,n-1]+=1/(33*C[n]*p);A[n,n]-=1/(33*C[n]*p)
    dt=.01;E=expm(A*dt);F=np.linalg.solve(A,(E-np.eye(N))@B)
    def sim(u):
        x=np.zeros(N);o=[]
        for q in u: x=E@x+F*q;o.append(x[n])
        return np.array(o)
    v=sim(np.ones(20000));rise=(np.argmax(v>.9)-np.argmax(v>.1))*dt
    h=int(500/f/dt);v=sim(np.tile(np.r_[np.ones(h),np.zeros(h)],30))[-2*h:]
    if wave: return v,dt,rise
    return rise,v.max(),v.min(),(v>.7).sum()*dt,(v<.3).sum()*dt
if __name__=='__main__':
    r=json.load(open(os.path.join(sys.argv[1],'rlc.json')))
    T=r['SCK middle'];g=lambda q:(q['C_pF'],q['L_nH'],q['R'])
    print('driver R from the datasheet table (30 pF, 2.2RC): strong 10 ns -> %.0f ohm, weak 40 ns -> %.0f'%(10/2.2/.03,40/2.2/.03))
    for lab,Rd in (('strong, typical guess 40',40),('strong, datasheet worst 150',150),('weak, datasheet worst 600',600)):
        for f in (25,50):
            for s in ('low C','middle','high C'):
                a=run(Rd,*g(r['SCK '+s]),f,10);print('%-28s %d MHz %-7s rise %.2f ns  levels %.2f..%.2f  time valid high %.1f low %.1f of %.0f ns'%(lab,f,s,a[0],a[2],a[1],a[3],a[4],500/f))
    for lab,kw in (('display input 5 pF',dict(cin=5)),('display input 20 pF',dict(cin=20)),('10 pF cap left off',dict(cin=10,ccap=0))):
        a=run(150,*g(T),50,**kw);print(lab,'150 ohm 50 MHz: rise %.2f, levels %.2f..%.2f, valid %.1f %.1f'%(a[0],a[2],a[1],a[3],a[4]))
