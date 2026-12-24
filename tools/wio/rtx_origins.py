"""The RTX baker's OptiX module with an origin per ray, which light baking needs.

Call patch(BUILD_DIR) before the first ray: it copies the baker's native sources
there, changes them so that trace() also takes [N,3] origins, and points
rtx_smoke at the copy. The baker's checkout is not touched.
"""
import os

import rtx_smoke


def patch(build):
    src, dst = rtx_smoke.NATIVE, rtx_smoke.Path(build) / "rtx_native"
    os.makedirs(dst, exist_ok=True)

    def edit(name, *subs):
        s = (src / name).read_text(encoding="utf8")
        for a, b in subs:
            assert s.count(a) == 1, (name, a)
            s = s.replace(a, b)
        if not (dst / name).exists() or (dst / name).read_text(encoding="utf8") != s:
            (dst / name).write_text(s, encoding="utf8")

    edit("params.h", ("    float tmax;\n", "    float tmax;\n    unsigned int each;          // origin holds one per ray\n"))
    edit("device.cu", ("params.origin[0]", "params.origin[params.each ? i : 0]"))
    edit("host.cpp", ("origin.dim()==1 && origin.size(0)==3", "((origin.dim()==1 && origin.size(0)==3) || origin.sizes()==directions.sizes())"),
         ("static_cast<unsigned int>(n), tmin, tmax}", "static_cast<unsigned int>(n), tmin, tmax, origin.dim()==2 ? 1u : 0u}"))
    rtx_smoke.NATIVE, rtx_smoke.BUILD = dst, rtx_smoke.Path(build) / "rtx_build"
