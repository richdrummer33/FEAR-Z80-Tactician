#!/usr/bin/env python3
"""Can the statue and the room share two 16-entry palettes, cell by cell?

Input is the requirement-set dump from ROOM_BUNDLE_PALETTE_SETS, one line per
DISTINCT per-cell colour set: a 64-bit mask and how many cells wanted it.

The masks are over ABSTRACT COLOURS, not byte values, which is the whole point.
A byte means different things in the two palettes -- v is the ambient colour of
semantic v in palette 0 and its lit colour in palette 1 -- so counting bytes
conflates colours that have to coexist, and makes the problem look easier than
it is. Ids are:

    0..7    ambient colour of semantic v
    8..15   lit colour of semantic v
    16..    hero colour, (family*5 + shade)*2 + lit

The constraint being checked: the VDP picks a palette per 8x8 CELL, so every
colour a cell shows must come from one of two 16-entry palettes. Two hard
consequences fall out before any search runs:

  - more than 32 distinct colours in the scene is infeasible outright, since
    the two palettes together hold 32;
  - if either side's own colours exceed 16 on their own, that side has to be
    split across both palettes, which then constrains every mixed cell.

--unlit projects each hero lit/ambient pair onto one colour, i.e. the statue
opts out of the room's dynamic light bit and is drawn by its own baked shading
alone. That halves the hero's colour count and is the single biggest lever in
the problem.

Usage: assign_bg_palettes.py SETS_DIR  (expects sets-1.txt .. sets-3.txt)
"""
import sys, itertools, os

SETS = sys.argv[1] if len(sys.argv) > 1 else 'build/probe'
SEM=["BLACK","CEILING","FLOOR","FAR","MID","NEAR","FAR_MID","MID_NEAR"]
def bits(m):
    o=[];i=0
    while m:
        if m&1:o.append(i)
        m>>=1;i+=1
    return o
pc=lambda m: bin(m).count("1")
ROOM=(1<<16)-1

def nm(i,unlit):
    if i<8: return f"amb:{SEM[i]}"
    if i<16: return f"lit:{SEM[i-8]}"
    k=i-16
    if unlit:
        f,s=divmod(k,5); return f"hero:f{f}s{s}"
    fs,l=divmod(k,2); f,s=divmod(fs,5)
    return f"hero:f{f}s{s}"+("/lit" if l else "")

def proj_unlit(m):
    out=m&ROOM
    for b in bits(m&~ROOM):
        out|=1<<(16+(b-16)//2)
    return out

def solve(fam,unlit):
    rows={}
    for l in open(f'{SETS}/sets-{fam}.txt'):
        a,b=l.split(); m=int(a)
        if unlit: m=proj_unlit(m)
        rows[m]=rows.get(m,0)+int(b)
    rows=list(rows.items()); total=sum(c for _,c in rows)
    uni=0
    for m,_ in rows: uni|=m
    roomU=uni&ROOM; heroU=uni&~ROOM
    tag=f"F={fam} {'statue-unlit' if unlit else 'as measured '}"
    if pc(uni)>32:
        print(f"{tag}: {pc(uni)} colours  -> INFEASIBLE (two palettes hold 32)")
        return
    rb,hb=bits(roomU),bits(heroU)
    best=None
    sl0=16-len(rb); sl1=16-len(hb)
    if sl0<0 or sl1<0:
        print(f"{tag}: {pc(uni)} colours (room {len(rb)}, hero {len(hb)}) "
              f"-> one side alone exceeds 16; needs a split of that side")
        return
    for k in range(min(sl0,len(hb)),-1,-1):
        for A in itertools.combinations(hb,k):
            P0=roomU
            for c in A: P0|=1<<c
            for j in range(min(sl1,len(rb)),-1,-1):
                for B in itertools.combinations(rb,j):
                    P1=heroU
                    for c in B: P1|=1<<c
                    bad=sum(c for m,c in rows if (m&~P0) and (m&~P1))
                    if best is None or bad<best[0]:
                        best=(bad,P0,P1)
                    if bad==0: break
                if best[0]==0: break
            if best[0]==0: break
        if best[0]==0: break
    bad,P0,P1=best
    print(f"{tag}: {pc(uni)} colours (room {len(rb)}, hero {len(hb)})  "
          f"|P0|={pc(P0)} |P1|={pc(P1)}  unsatisfied={bad} ({100.0*bad/total:.3f}%)"
          f"  {'FEASIBLE' if bad==0 else ''}")
    if bad==0:
        print("   P0: "+", ".join(nm(b,unlit) for b in bits(P0)))
        print("   P1: "+", ".join(nm(b,unlit) for b in bits(P1)))

for fam in (1,2,3):
    solve(fam,False); solve(fam,True); print()
