#!/usr/bin/env python3
"""Exact optimum for the two-palette background assignment.

With the statue forced unlit the colour universe drops to 19, so each 16-entry
palette excludes exactly three of them. That makes the problem small enough to
settle by enumeration rather than annealing: pick the 3 colours palette 0 drops
(A) and the 3 palette 1 drops (B), disjoint -- a colour in neither palette
could never be drawn at all. A cell is then unsatisfiable exactly when its
colour set touches both A and B, because it fits neither palette whole.

C(19,3) * C(16,3) = 542,640 pairs, so this is an exact minimum, not a search
result that might be one swap away from better.

Usage: exact_bg_palettes.py SETS_DIR FAMILIES
"""
import sys
from itertools import combinations

ROOM=(1<<16)-1
SEM=['BLACK','CEILING','FLOOR','FAR','MID','NEAR','FAR_MID','MID_NEAR']

def bits(m):
    o=[];i=0
    while m:
        if m&1: o.append(i)
        m>>=1; i+=1
    return o

def name(b):
    if b<8:  return 'amb:'+SEM[b]
    if b<16: return 'lit:'+SEM[b-8]
    k=b-16; fs,l=divmod(k,2); f,s=divmod(fs,5)
    return f'hero:f{f}s{s}'+('/LIT' if l else '')

d=sys.argv[1]; fam=int(sys.argv[2])
rows={}
for line in open(f'{d}/sets-{fam}.txt'):
    a,b=line.split(); rows[int(a)]=rows.get(int(a),0)+int(b)
rows=sorted(rows.items(), key=lambda r:-r[1])
total=sum(c for _,c in rows)
uni=0
for m,_ in rows: uni|=m
U=bits(uni)
print(f"F={fam}: {len(U)} colours, {len(rows)} sets, {total} cells")
CAP=16
drop=len(U)-CAP
if drop<0: drop=0
if 2*CAP<len(U):
    print("  INFEASIBLE BY COUNTING"); sys.exit(0)

best=None
for A in combinations(U,drop):
    ma=0
    for b in A: ma|=1<<b
    rest=[b for b in U if b not in A]
    # only sets that touch A can fail, so pre-filter once per A
    cand=[(m,c) for m,c in rows if m&ma]
    for B in combinations(rest,drop):
        mb=0
        for b in B: mb|=1<<b
        n=0
        for m,c in cand:
            if m&mb: n+=c
        if best is not None and n>=best[0]: continue
        best=(n,ma,mb)
        if n==0: break
    if best and best[0]==0: break

n,ma,mb=best
P0=uni&~ma; P1=uni&~mb
# One stable line for CI to assert against, so a change in the human-readable
# report below cannot silently break the check.
print(f"EXACT_BG_PALETTES colours={len(U)} unsatisfied={n} total={total}")
print(f"  EXACT OPTIMUM: unsatisfied={n} cells ({100.0*n/total:.4f}%)")
print(f"  |P0|={bin(P0).count('1')} drops {[name(b) for b in bits(ma)]}")
print(f"  |P1|={bin(P1).count('1')} drops {[name(b) for b in bits(mb)]}")
print(f"  P0 = {sorted(name(b) for b in bits(P0))}")
print(f"  P1 = {sorted(name(b) for b in bits(P1))}")
if n:
    print("  failing cell sets:")
    for m,c in rows:
        if (m&~P0) and (m&~P1):
            print(f"    x{c:<6} needs {sorted(name(b) for b in bits(m))}")
            print(f"            P0 lacks {sorted(name(b) for b in bits(m&~P0))}"
                  f"  P1 lacks {sorted(name(b) for b in bits(m&~P1))}")
