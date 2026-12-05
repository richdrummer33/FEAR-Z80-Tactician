#!/usr/bin/env python3
"""Verify the substitution nudge closes the residual cells of a palette pair.

The exact solver leaves a handful of cells that fit neither palette. Rather
than spend a palette entry on them, each missing colour is remapped to the
nearest colour the chosen palette does hold -- one stop along the same ramp,
so the cell loses a shade boundary it was already close to rather than
changing hue. A substitution is only allowed when the target is already
present in that same cell, which guarantees the cell's colour count does not
grow and that no new hue appears anywhere on screen.

Usage: nudge_check.py SETS_DIR FAMILIES
"""
import sys
ROOM=(1<<16)-1
SEM=['BLACK','CEILING','FLOOR','FAR','MID','NEAR','FAR_MID','MID_NEAR']
B=lambda n:1<<n
def bits(m):
    o=[];i=0
    while m:
        if m&1:o.append(i)
        m>>=1;i+=1
    return o
def name(b):
    if b<8: return 'amb:'+SEM[b]
    if b<16: return 'lit:'+SEM[b-8]
    k=b-16; fs,l=divmod(k,2); f,s=divmod(fs,5)
    return f'hero:f{f}s{s}'+('/LIT' if l else '')
IDX={}
for b in range(80): IDX[name(b)]=b

# one stop along the same ramp, dark-ward: NEAR->MID, FLOOR->MID
SUB={ IDX['amb:NEAR']:IDX['amb:MID'],
      IDX['amb:FLOOR']:IDX['amb:MID'],
      IDX['lit:FLOOR']:IDX['lit:FAR'],
      IDX['lit:NEAR']:IDX['lit:MID'] }

def nudge(m,P):
    """Remap m's colours missing from P, but only onto targets already in m."""
    out=m
    for b in bits(m&~P):
        t=SUB.get(b)
        if t is None or not (m>>t)&1: return None   # no legal substitution
        out = (out & ~B(b)) | B(t)
    return out if (out&~P)==0 else None

d=sys.argv[1]; fam=int(sys.argv[2])
rows={}
for line in open(f'{d}/sets-{fam}.txt'):
    a,b=line.split(); rows[int(a)]=rows.get(int(a),0)+int(b)
total=sum(rows.values())
P0=0
for s in ['amb:BLACK','amb:CEILING','amb:FAR','amb:MID','hero:f0s0','hero:f0s2',
          'hero:f0s4','hero:f1s0','hero:f1s2','hero:f1s4','hero:f2s0','hero:f2s2',
          'hero:f2s4','lit:CEILING','lit:FAR','lit:MID']: P0|=B(IDX[s])
P1=0
for s in ['amb:BLACK','amb:CEILING','amb:FAR','amb:FLOOR','amb:MID','amb:NEAR',
          'hero:f0s0','hero:f0s2','hero:f0s4','hero:f1s0','hero:f1s2','hero:f1s4',
          'lit:CEILING','lit:FAR','lit:FLOOR','lit:MID']: P1|=B(IDX[s])
clean=nudged=fail=0
for m,c in sorted(rows.items(), key=lambda r:-r[1]):
    if (m&~P0)==0 or (m&~P1)==0: clean+=c; continue
    if nudge(m,P0) is not None or nudge(m,P1) is not None:
        nudged+=c
        print(f"  nudged x{c} {sorted(name(b) for b in bits(m))}")
    else:
        fail+=c
        print(f"  FAIL  x{c} {sorted(name(b) for b in bits(m))}")
print(f"\n  direct fit {clean}/{total}  nudged {nudged}  unsatisfied {fail}")
