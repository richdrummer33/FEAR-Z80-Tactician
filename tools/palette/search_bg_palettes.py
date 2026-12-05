#!/usr/bin/env python3
"""Search directly for the two 16-entry palettes, allowing either side to split.

assign_bg_palettes.py only considers constructions that keep all of one side's
colours together (all room colours in one palette, all hero colours in the
other, each topped up from the opposite side). That is the natural shape of the
problem and it is enough to decide the easy cases, but it cannot express the
one that matters once the colour count drops under 32: splitting the HERO
colours across both palettes, so that mixed cells meet the room in one palette
and hero-only cells use the other.

This searches over the palettes themselves -- two bitmasks, at most 16 bits set
each -- by annealing, with cells weighted by how often they occur. Pure-room
cells pin the room colours almost immediately, so the search spends its time
where the difficulty is.

Usage: search_bg_palettes.py SETS_DIR FAMILIES [--unlit]
"""
import sys, random, math

ROOM=(1<<16)-1
pc=lambda m: bin(m).count("1")
def bits(m):
    o=[];i=0
    while m:
        if m&1:o.append(i)
        m>>=1;i+=1
    return o
def proj_unlit(m):
    out=m&ROOM
    for b in bits(m&~ROOM): out|=1<<(16+(b-16)//2)
    return out

d=sys.argv[1]; fam=int(sys.argv[2]); unlit="--unlit" in sys.argv
rows={}
for l in open(f'{d}/sets-{fam}.txt'):
    a,b=l.split(); m=int(a)
    if unlit: m=proj_unlit(m)
    rows[m]=rows.get(m,0)+int(b)
rows=sorted(rows.items(), key=lambda r:-r[1])
total=sum(c for _,c in rows)
uni=0
for m,_ in rows: uni|=m
U=bits(uni); CAP=16
print(f"F={fam}{' unlit' if unlit else ''}: {len(U)} colours, {len(rows)} sets, {total} cells")
if len(U)>2*CAP:
    print(f"  INFEASIBLE BY COUNTING ({len(U)} > {2*CAP})"); sys.exit(0)

def bad(P0,P1):
    n=0
    for m,c in rows:
        if (m&~P0) and (m&~P1): n+=c
    return n

def trim(P):
    while pc(P)>CAP:
        bs=bits(P)
        # drop the colour that costs the fewest cells
        best=None
        for b in bs:
            Q=P&~(1<<b)
            sc=sum(c for m,c in rows if (m&~Q)==0)
            if best is None or sc>best[0]: best=(sc,b)
        P&=~(1<<best[1])
    return P

best=None
for restart in range(8):
    roomU=uni&ROOM; heroU=uni&~ROOM
    if restart==0:
        P0=trim(roomU|heroU); P1=trim(heroU|roomU)
    else:
        P0=0;P1=0
        for b in U:
            if random.random()<0.5: P0|=1<<b
            else: P1|=1<<b
        P0=trim(P0);P1=trim(P1)
    cur=bad(P0,P1)
    T=total*0.02
    for step in range(4000):
        T=max(1.0,total*0.02*math.exp(-step/700))
        side=random.randint(0,1)
        P=[P0,P1]
        b=random.choice(U)
        Q=P[side]^(1<<b)
        if pc(Q)>CAP: continue
        P[side]=Q
        nb=bad(P[0],P[1])
        if nb<=cur or random.random()<math.exp((cur-nb)/T):
            P0,P1=P; cur=nb
        if cur==0: break
    if best is None or cur<best[0]:
        best=(cur,P0,P1)
    if best[0]==0: break
cur,P0,P1=best
print(f"  |P0|={pc(P0)} |P1|={pc(P1)}  unsatisfied={cur} ({100.0*cur/total:.3f}%)"
      f"  {'FEASIBLE' if cur==0 else ''}")
