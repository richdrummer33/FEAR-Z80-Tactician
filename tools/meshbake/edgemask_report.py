#!/usr/bin/env python3
"""Edge-mask prototype, step 3: numbers from a fit (edgemask_eval.py).

    python edgemask_report.py TRUTHDIR [--tag full]

Mean error per pixel (the bake's units) of the bake's fit and of fits with
E masked cells a view; masked cells a view; along walks and turns, the
masked tiles each new view needs that the last D slots do not hold.
"""
import argparse
import json
import os
import sys
from collections import OrderedDict

import numpy as np
import torch

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import edgemask as em  # noqa: E402


def sequences(V):
    """tag -> view indices in walk order (walk tags hold one heading each)."""
    seq = OrderedDict()
    for i, v in enumerate(V):
        seq.setdefault(v[4], []).append(i)
    return {k: v for k, v in seq.items() if k != "rand"}


def cache_sim(keys_per_view, slots):
    """LRU of `slots` composed tiles; the shown view's tiles are locked.
    -> new tiles per view change (list), views whose tiles did not fit."""
    lru = OrderedDict()
    new, over = [], 0
    for ks in keys_per_view:
        n = 0
        for k in ks:
            if k in lru:
                lru.move_to_end(k)
            else:
                n += 1
                lru[k] = 1
        while len(lru) > slots:
            lru.popitem(last=False)
        if len(set(ks)) > slots // 2:
            over += 1
        new.append(n)
    return new, over


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("tdir")
    ap.add_argument("--tag", default="full")
    o = ap.parse_args()
    F = torch.load(os.path.join(o.tdir, "fit_%s.pt" % o.tag), weights_only=False)
    V = F["views"]
    e1, ep, emk = F["e1"], F["ep"], F["em"]
    rep = {"views": len(V)}
    kind0, err0 = em.choose(e1, ep, emk, max_e=0)
    rep["bake_err"] = float(err0.mean())
    rep["single_err"] = float(e1.mean())
    rep["mask_every_cell_err"] = float(torch.minimum(emk, err0).mean())
    rows = []
    seqs = sequences(V)
    for E in (8, 16, 24, 32, 48, 64):
        for mg in (0.05, 0.25):
            kind, err = em.choose(e1, ep, emk, max_e=E, mgain=mg)
            nm = (kind == 2).sum(1).float()
            r = {"E": E, "mgain": mg, "err": float(err.mean()), "gain_pct": 100 * (1 - float(err.mean()) / rep["bake_err"]),
                 "masked_mean": float(nm.mean()), "masked_p95": float(nm.quantile(0.95))}
            # composed tiles per view change, walks (forward / strafe) and turns
            for D in (32, 64, 96):
                news = {"walk": [], "turn": []}
                for tag, idx in seqs.items():
                    ks = []
                    for i in idx:
                        c = torch.nonzero(kind[i] == 2).squeeze(1)
                        ks.append(set(zip(F["P"][i][c].tolist(), F["Q"][i][c].tolist(), F["m"][i][c].tolist())))
                    new, over = cache_sim(ks, D)
                    news["turn" if tag.startswith("turn") else "walk"] += new[1:]
                r["new_D%d" % D] = {k: round(float(np.mean(v)), 1) for k, v in news.items()}
            # no cache: how many differ from the last view only
            rows.append(r)
            print(json.dumps(r))
    rep["rows"] = rows
    json.dump(rep, open(os.path.join(o.tdir, "report_%s.json" % o.tag), "w"), indent=1)
    print(json.dumps({k: v for k, v in rep.items() if k != "rows"}))


if __name__ == "__main__":
    main()
