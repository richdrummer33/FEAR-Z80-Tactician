#!/usr/bin/env python3
"""Streaming view bake: render, shade and snap in memory, no raw files.

Each of JOBS workers runs its own baker (ROOM_BUNDLE_VIEWS_STREAM: every
view's capture, floor coverage and colour ids down a pipe, in pose order),
shades each view in memory (tt_shade.shade_core) and then either

  shade      writes the shaded phases and truth (OUT/s/view-NNNNNNN.{a,b}.ids,
             .truth) -- for a training sample (--every K: every K-th pose);
  pairsnap   snaps to the fixed set (--vocab) as persp_tiles.py pairsnap
             does and keeps only the name words: OUT/layouts.npy (A) and
             OUT/layouts_b.npy (B), plus OUT/pairsnap.json.

pairsnap keeps a per-worker cache from a cell's exact truth pixels to its
tile choice, so a cell seen before -- at any node or heading -- is never
matched again (most cells repeat: walls, floor, ceiling).

Usage: stream_bake.py POSES OUT {shade|pairsnap} [--jobs 4] [--every 1]
           [--vocab VOCAB.npy] [--gain 0.05] [--max-b 128] [--batch 256]
           [--shade "OPTIONS"]
"""
import argparse
import json
import multiprocessing as mp
import os
import shlex
import subprocess
import sys
import time

os.environ.setdefault("OMP_NUM_THREADS", "1")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "1")
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.abspath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(ROOT, "tools", "turntable"))
import tt_shade as tt  # noqa: E402

H, W = 144, 160
CAP_BYTES = H * W * tt.CAP.itemsize
FCOV_BYTES = 2 * H * W
IDS_BYTES = H * W
VIEW_BYTES = CAP_BYTES + FCOV_BYTES + IDS_BYTES
DESIGN = os.path.join(ROOT, "tools", "generated", "turntable_hero_palette.json")
THRESH = os.path.join(ROOT, "build", "tt", "tt_thresholds.json")
BASE_SHADE = "--name view --width 160 --stops 5 --aa-cells 0"


def read_exact(f, n):
    buf = bytearray()
    while len(buf) < n:
        b = f.read(n - len(buf))
        if not b:
            raise EOFError("baker stream ended early")
        buf += b
    return bytes(buf)


class Snapper:
    """persp_tiles.pairsnap for a stream, with a cell cache."""

    def __init__(self, vocab_path, lock, gain, max_b):
        import vocab_probe as vp
        import persp_tiles as ptl
        vp.init(DESIGN, lock)
        self.vp, self.ptl = vp, ptl
        self.vocab = np.load(vocab_path)
        self.K = len(self.vocab)
        VF = vp.features(self.vocab[:, 0], self.vocab[:, 1:])
        self.cand = np.concatenate([vp.flip(VF, f) for f in range(4)])
        self.gain, self.max_b = gain, max_b
        self.cache = {}            # truth cell bytes -> (wa_s1, wa_pair, wb_pair, e1, ep)
        self.hits = self.misses = 0

    def word(self, ci):
        slot, f = ci % self.K, ci // self.K
        return slot | ((f & 1) << 9) | ((f >> 1) << 10) | (self.vocab[slot, 0].astype(np.int64) << 11)

    def fill(self, keys):
        """Match the cells not yet cached (keys: list of 192-byte strings)."""
        miss = list({k for k in keys if k not in self.cache})
        self.misses += len(miss)
        self.hits += len(keys) - len(miss)
        if not miss:
            return
        vp, cand = self.vp, self.cand
        T = self.ptl.rgb_features(np.frombuffer(b"".join(miss), np.uint8).reshape(len(miss), 192))
        s1, d1 = vp.nearest(T, cand)
        b, _ = vp.nearest(2 * T - cand[s1], cand)
        a, _ = vp.nearest(2 * T - cand[b], cand)
        b, _ = vp.nearest(2 * T - cand[a], cand)
        dp = (((cand[a] + cand[b]) / 2 - T) ** 2).sum(1)
        ws, wa, wb = self.word(s1), self.word(a), self.word(b)
        for i, k in enumerate(miss):
            self.cache[k] = (int(ws[i]), int(wa[i]), int(wb[i]), float(d1[i]) / 64.0, float(dp[i]) / 64.0)

    def views(self, truths):
        """truths: list of (144, 160, 3) uint8 -> A, B words (n x 360), stats."""
        keys = []
        for T in truths:
            c = T.reshape(18, 8, 20, 8, 3).transpose(0, 2, 1, 3, 4).reshape(360, 192)
            keys.append([c[i].tobytes() for i in range(360)])
        self.fill([k for ks in keys for k in ks])
        n = len(truths)
        LA = np.zeros((n, 360), np.uint16)
        LB = np.zeros((n, 360), np.uint16)
        e1s, eps, nbs = [], [], []
        for v, ks in enumerate(keys):
            r = np.array([self.cache[k] for k in ks])
            ws, wa, wb, e1, ep = r[:, 0], r[:, 1], r[:, 2], r[:, 3], r[:, 4]
            gain = e1 - ep
            use = gain >= self.gain
            idx = np.nonzero(use)[0]
            if len(idx) > self.max_b:
                drop = idx[np.argsort(gain[idx])[:len(idx) - self.max_b]]
                use[drop] = False
            LA[v] = np.where(use, wa, ws)
            LB[v] = np.where(use, wb, LA[v])
            e1s.append(e1.mean())
            eps.append(np.where(use, ep, e1).mean())
            nbs.append(int(use.sum()))
        return LA, LB, e1s, eps, nbs


def worker(args):
    k, poses, o = args
    shade_o = tt.parser().parse_args(["-", "-"] + shlex.split(BASE_SHADE) +
                                     ["--design", DESIGN, "--thresholds", THRESH] +
                                     shlex.split(o.shade) +
                                     (["--truth"] if o.mode == "pairsnap" else []))
    tt.setup(shade_o, THRESH)
    pf = os.path.join(o.out, "poses.%02d" % k)
    with open(pf, "w") as f:
        f.writelines(p for p in poses)
    ids_of = [int(p.split()[0]) for p in poses]
    env = dict(os.environ, ROOM_BUNDLE_VIEWS=pf, ROOM_BUNDLE_VIEWS_STREAM="1")
    baker = subprocess.Popen([o.baker, "/nonexistent"], stdout=subprocess.PIPE,
                             stderr=subprocess.DEVNULL, env=env, cwd=ROOT, bufsize=1 << 20)
    snap = Snapper(o.vocab, o.lock, o.gain, o.max_b) if o.mode == "pairsnap" else None
    t0 = time.time()
    out_ids, LA, LB, e1s, eps, nbs = [], [], [], [], [], []
    batch_ids, batch_truth = [], []
    t_shade = t_snap = 0.0

    def flush():
        nonlocal t_snap
        if not batch_ids:
            return
        ts = time.time()
        a, b, e1, ep, nb = snap.views(batch_truth)
        t_snap += time.time() - ts
        out_ids.extend(batch_ids)
        LA.append(a)
        LB.append(b)
        e1s.extend(e1)
        eps.extend(ep)
        nbs.extend(nb)
        batch_ids.clear()
        batch_truth.clear()

    for vid in ids_of:
        raw = read_exact(baker.stdout, VIEW_BYTES)
        cap = np.frombuffer(raw[:CAP_BYTES], tt.CAP).reshape(H, W)
        fraw = np.frombuffer(raw[CAP_BYTES:CAP_BYTES + FCOV_BYTES], np.uint8)
        ids = np.frombuffer(raw[CAP_BYTES + FCOV_BYTES:], np.uint8).reshape(H, W)
        ts = time.time()
        A, B, T, _ = tt.shade_core(ids, cap, fraw)
        t_shade += time.time() - ts
        if o.mode == "shade":
            base = os.path.join(o.out, "s", "view-%07d" % vid)
            A.astype(np.uint8).tofile(base + ".a.ids")
            B.astype(np.uint8).tofile(base + ".b.ids")
            if T is not None:
                T.tofile(base + ".truth")
        else:
            batch_ids.append(vid)
            batch_truth.append(T.reshape(H, W, 3))
            if len(batch_ids) >= o.batch:
                flush()
    if snap:
        flush()
    baker.stdout.close()
    baker.wait()
    os.remove(pf)
    rep = {"views": len(ids_of), "wall_s": time.time() - t0, "shade_s": t_shade,
           "snap_s": t_snap}
    if snap:
        rep.update(cache_cells=len(snap.cache), hits=snap.hits, misses=snap.misses)
        np.savez(os.path.join(o.out, "part.%02d.npz" % k), ids=np.array(out_ids),
                 a=np.concatenate(LA), b=np.concatenate(LB), e1=np.array(e1s),
                 ep=np.array(eps), nb=np.array(nbs))
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("poses")
    ap.add_argument("out")
    ap.add_argument("mode", choices=("shade", "pairsnap"))
    ap.add_argument("--jobs", type=int, default=os.cpu_count())
    ap.add_argument("--every", type=int, default=1)
    ap.add_argument("--vocab")
    ap.add_argument("--lock")
    ap.add_argument("--gain", type=float, default=0.05)
    ap.add_argument("--max-b", type=int, default=128)
    ap.add_argument("--batch", type=int, default=256)
    ap.add_argument("--shade", default="", help="extra tt_shade options")
    ap.add_argument("--baker", default=os.path.join(ROOT, "build", "tt", "bake"))
    o = ap.parse_args()
    if o.mode == "pairsnap":
        assert o.vocab and o.lock, "pairsnap needs --vocab and --lock"
    os.makedirs(os.path.join(o.out, "s"), exist_ok=True)
    poses = [p for p in open(o.poses) if p.strip()][::o.every]
    # contiguous slices: a worker's views share nodes, so its cache hits more
    n = len(poses)
    cut = [n * k // o.jobs for k in range(o.jobs + 1)]
    t0 = time.time()
    with mp.Pool(o.jobs) as pool:
        reps = pool.map(worker, [(k, poses[cut[k]:cut[k + 1]], o) for k in range(o.jobs)])
    wall = time.time() - t0
    rep = {"views": n, "jobs": o.jobs, "wall_s": round(wall, 1),
           "ms_per_view_wall": round(1000 * wall / max(n, 1), 2),
           "workers": [{k: (round(v, 2) if isinstance(v, float) else v) for k, v in r.items()}
                       for r in reps]}
    if o.mode == "pairsnap":
        ids, A, B, e1, ep, nb = [], [], [], [], [], []
        for k in range(o.jobs):
            z = np.load(os.path.join(o.out, "part.%02d.npz" % k))
            ids.append(z["ids"]), A.append(z["a"]), B.append(z["b"])
            e1.append(z["e1"]), ep.append(z["ep"]), nb.append(z["nb"])
            os.remove(os.path.join(o.out, "part.%02d.npz" % k))
        ids = np.concatenate(ids)
        N = int(ids.max()) + 1
        LA = np.zeros((N, 360), np.uint16)
        LB = np.zeros((N, 360), np.uint16)
        LA[ids], LB[ids] = np.concatenate(A), np.concatenate(B)
        np.save(os.path.join(o.out, "layouts.npy"), LA)
        np.save(os.path.join(o.out, "layouts_b.npy"), LB)
        nb = np.concatenate(nb)
        rep.update(single_err_per_px=float(np.concatenate(e1).mean()),
                   dither_err_per_px=float(np.concatenate(ep).mean()),
                   b_cells={"mean": float(nb.mean()), "p95": int(np.percentile(nb, 95)),
                            "max": int(nb.max())})
    json.dump(rep, open(os.path.join(o.out, "stream_%s.json" % o.mode), "w"), indent=1)
    print(json.dumps(rep, indent=1))


if __name__ == "__main__":
    main()
