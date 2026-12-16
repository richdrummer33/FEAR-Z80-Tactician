"""torch_trace.py with NVIDIA OptiX for visibility: the RTX cores find each
primary ray's triangle, distance and barycentrics (rtx_native/, built by
rtx_smoke.py), and torch_trace's own shading runs on them. Everything the
GPU tracer can do (light cache, moving sun, shafts, bloom, the player's
shadow, ...) is torch_trace's, so a new effect lands in both at once;
backend="torch" keeps torch_trace's rasteriser, for A/B checks (rtx_ab.py).
"""
import numpy as np
import torch

import torch_trace
from torch_trace import parse_args, read_soup, read_shaft, read_lcache, build_mips  # noqa: F401 (re-exported)


class TorchTracer(torch_trace.TorchTracer):
    c_stderr = None                     # show the C tracer's errors

    def __init__(self, soup, trace_args, focal, W=160, H=144, headings=64, device="cuda",
                 c_tracer=None, frag_chunk=8_000_000, backend="optix"):
        self.backend = backend
        self._rt_scene = None
        super().__init__(soup, trace_args, focal, W, H, headings, device, c_tracer, frag_chunk)
        o = self.o
        print("[LIGHTING] Shafts: %s  Sun path: %s  Bloom: %s  Player shadow: %s"
              % (o["shaft"], o["sunpath"], o["bloom"], o["pshadow"]), flush=True)
        grids = ([(az, sh) for az, _, sh in self.sunsteps[2]] if self.sunsteps
                 else [(o["sun"][0], self.shaft)])
        for az, sh in grids:
            if sh is None:
                print("  Sun %.1f deg: shafts off" % az)
                continue
            g = sh[0]
            lit = int(torch.count_nonzero(g).item())
            print("  Sun %.1f deg: %s/%s lit voxels (%.3f%%)" % (az, f"{lit:,}", f"{g.numel():,}",
                                                                100 * lit / g.numel()))

    def rt_scene(self):
        if self._rt_scene is None:
            import rtx_smoke
            from types import SimpleNamespace
            device = self.P.get_device()
            args = SimpleNamespace(device=device, verbose=False)
            _, load, cuda, nvcc, inc, version, major, minor, _ = rtx_smoke.setup(args)
            ext, ptx = rtx_smoke.build_extension(args, load, cuda, nvcc, inc, version, major, minor)
            self._rt_scene = ext.Scene(self.P.contiguous(), ptx)
            print("OptiX GAS: %d triangles, %.2f MiB" % (self.ntri, self._rt_scene.gas_bytes() / 2**20), flush=True)
        return self._rt_scene

    def headings(self):
        """Each supersample's heading, in directions() order."""
        return torch.arange(self.NH * self.H * self.SS * self.W * self.SS, device=self.dev) \
            // (self.H * self.SS * self.W * self.SS)

    def directions(self):
        """Every supersample's ray of every heading."""
        SW, SH = self.W * self.SS, self.H * self.SS
        idx = torch.arange(self.NH * SH * SW, device=self.dev)
        hh, rem = idx // (SH * SW), idx % (SH * SW)
        return self._dirs(hh, rem // SW, rem % SW)

    def optix_hits(self, o, d):
        # Original Moller-Trumbore accepts t strictly greater than 1e-3.
        tmin = float(np.nextafter(np.float32(1e-3), np.float32(np.inf)))
        tri, tuv = self.rt_scene().trace(o.contiguous(), d.contiguous(), tmin)
        return tri.long(), tuv

    def _mirror_hits(self, o2, r, P, t, n, P0):
        """OptiX: trace from the mirrored eye through a scene of only the
        triangles in front of the mirror's plane (cached per plane)."""
        key = (tuple(torch.round(n * 64).long().tolist()), int(round(float((P0 * n).sum()))))
        cache = self.__dict__.setdefault("_mir_scenes", {})
        if key not in cache:
            side = ((self.P - P0) * n).sum(2)                    # T 3
            # in front of the plane, and not the mirror itself (the rays start behind it)
            keep = torch.nonzero((side >= -1.0).all(1) & ~(side.abs() < 1.0).all(1)).squeeze(1)
            from types import SimpleNamespace
            import rtx_smoke
            self.rt_scene()
            args = SimpleNamespace(device=self.P.get_device(), verbose=False)
            _, load, cuda, nvcc, inc, version, major, minor, _ = rtx_smoke.setup(args)
            ext, ptx = rtx_smoke.build_extension(args, load, cuda, nvcc, inc, version, major, minor)
            cache[key] = (ext.Scene(self.P[keep].contiguous(), ptx), keep)
        sc, keep = cache[key]
        tri, tuv = sc.trace(o2.contiguous(), r.contiguous(), 1e-3)
        tri = tri.long()
        hit = tri >= 0
        tri = torch.where(hit, keep[tri.clamp_min(0)], torch.full_like(tri, -1))
        return tri, tuv[:, 0], tuv[:, 1], tuv[:, 2]

    def render_hits(self, o, d, tri, tuv=None):
        hh = self.headings()
        c = torch.empty((len(d), 3), device=self.dev)
        step = 1 << 21
        self._mks = [] if self.anim_cols is not None else None
        self._geo = [] if self.o["edge"] else None
        for a in range(0, len(d), step):
            b = min(a + step, len(d))
            c[a:b] = self._shade(o, d[a:b], tri[a:b], hh[a:b], None if tuv is None else tuv[a:b])
        return self._finish(c, d, tri)

    @torch.no_grad()
    def node(self, x, y, z, pitch=None):
        if self.backend == "torch":
            return super().node(x, y, z, pitch)
        self.set_pitch(pitch)
        if self.backend != "optix":
            raise ValueError("Unknown backend: " + self.backend)
        if self.sunsteps:
            self._sun_for(float(x))
        o = torch.tensor([x, y, z], dtype=torch.float32, device=self.dev)
        if self.ps is not None:
            self._ps_node(o)
        d = self.directions()
        tri, tuv = self.optix_hits(o, d)
        return self.render_hits(o, d, tri, tuv)


stream_views = torch_trace.stream_views
