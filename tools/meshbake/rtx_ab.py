"""Real geometry comparison. Identical camera rays, lighting, and shading for both backends."""
import json
from pathlib import Path
import time
import numpy as np
import torch
from PIL import Image


def timed(t, fn):
    if t.dev.type == 'cuda': torch.cuda.synchronize(t.dev)
    a=time.perf_counter(); result=fn()
    if t.dev.type == 'cuda': torch.cuda.synchronize(t.dev)
    return result,(time.perf_counter()-a)*1000


def hit_metrics(t,o,d,ref,rt,tuv):
    # Recompute the reference winning intersection in bounded chunks, exactly as _shade does.
    n=len(ref); counts=dict(hit_miss=0, different_id=0, same_id=0, same_depth_other_id=0, other_depth=0, other_material=0, reference_invalid=0, same_id_large_error=0)
    max_t=max_uv=0.; max_rel=0.
    for a in range(0,n,262144):
        b=min(a+262144,n); r=ref[a:b]; s=rt[a:b]; vals=tuv[a:b]; dirs=d[a:b]
        counts['hit_miss']+=int(((r<0)!=(s<0)).sum())
        both=(r>=0)&(s>=0); same=both&(r==s); diff=both&(r!=s)
        counts['different_id']+=int(diff.sum()); counts['same_id']+=int(same.sum())
        valid=r>=0
        if not bool(valid.any()): continue
        ids=r[valid]; tr,ur,vr=t._isect(o,dirs[valid],ids)
        counts['reference_invalid']+=int((~torch.isfinite(tr)).sum())
        a1=vals[valid]; sv=s[valid]; good=torch.isfinite(tr)&(sv>=0)
        equal=good&(sv==ids); other=good&(sv!=ids)
        dt=(tr-a1[:,0]).abs(); tol=0.002+tr.abs()*1e-5
        counts['same_depth_other_id']+=int((other&(dt<=tol)).sum()); counts['other_depth']+=int((other&(dt>tol)).sum())
        counts['other_material']+=int((other&(t.M[ids]!=t.M[sv.clamp_min(0)])).sum())
        uv_err=torch.maximum((ur-a1[:,1]).abs(),(vr-a1[:,2]).abs())
        counts['same_id_large_error']+=int((equal&((dt>tol)|(uv_err>0.001))).sum())
        if bool(equal.any()):
            max_t=max(max_t,float(dt[equal].max())); max_rel=max(max_rel,float((dt[equal]/tr[equal].abs().clamp_min(1e-6)).max()))
            max_uv=max(max_uv,float(torch.maximum((ur-a1[:,1]).abs(),(vr-a1[:,2]).abs())[equal].max()))
    return dict(rays=n,**counts,max_same_id_t_error=max_t,max_same_id_relative_t_error=max_rel,max_same_id_uv_error=max_uv)


def pixel_metrics(a,b):
    err=np.abs(a.astype(np.int16)-b.astype(np.int16)); px=err.max(axis=-1)
    mse=float(np.mean(err.astype(np.float64)**2))
    return dict(pixels=int(px.size),changed_pct=float(np.mean(px>0)*100),gt8_pct=float(np.mean(px>8)*100),mae=float(err.mean()),max_error=int(err.max()),psnr_db=None if mse==0 else float(10*np.log10(255**2/mse)))


def sheets(folder,k,a,b,headings):
    # A, B, amplified absolute differences: one column per heading. Limit width.
    for start in range(0,len(a),8):
        aa=a[start:start+8]; bb=b[start:start+8]
        diff=np.minimum(np.abs(aa.astype(np.int16)-bb.astype(np.int16))*8,255).astype(np.uint8)
        panel=np.concatenate([np.concatenate(list(z),axis=1) for z in (aa,bb,diff)],axis=0)
        Image.fromarray(panel).save(folder/f'node_{k:06d}_headings_{headings[start]:02d}.png')


@torch.no_grad()
def compare(t,nodes,start_node,folder,spots=3,headings=4,pairsnap=None):
    folder=Path(folder); folder.mkdir(parents=True,exist_ok=True)
    keep=t.fw,t.rt,t.NH
    full=t.NH; count=min(headings,full)
    hs=np.floor(np.arange(count)*full/count).astype(int).tolist()
    picks=[start_node]
    for v in list(np.linspace(0,len(nodes)-1,max(2,spots-1)).round().astype(int)) + list(np.linspace(0,len(nodes)-1,max(2,spots*2)).round().astype(int)):
        if int(v) not in picks and len(picks)<min(spots,len(nodes)): picks.append(int(v))
    records=[]
    t.rt_scene() # Exclude one-time native build/GAS setup from comparisons.
    try:
        t.fw,t.rt,t.NH=keep[0][hs],keep[1][hs],count
        for k in picks:
            _,x,y,z=nodes[k]
            if t.sunsteps: t._sun_for(float(x))
            o=torch.tensor([x,y,z],dtype=torch.float32,device=t.dev)
            if getattr(t,'ps',None) is not None: t._ps_node(o)   # the player's shadow, both paths
            d=t.directions(); print(f'\nNode {k} @ ({x:g}, {y:g}, {z:g}); headings {hs}; {len(d):,} rays',flush=True)
            # Warm both paths once on the first node; retain neither output.
            if not records:
                warm,_=timed(t,lambda:t._visible(o)); del warm
                warm,_=timed(t,lambda:t.optix_hits(o,d)); del warm
            ref,ms_a=timed(t,lambda:t._visible(o))
            frags=t.last_frags
            a,shade_a=timed(t,lambda:t.render_hits(o,d,ref)); a=a.cpu().numpy()
            (rt,tuv),ms_b=timed(t,lambda:t.optix_hits(o,d))
            b,shade_b=timed(t,lambda:t.render_hits(o,d,rt,tuv)); b=b.cpu().numpy()
            # >>> RB ADDED FOR VOLUMETRIC LIGHT >>> #
            # Diagnose actual volumetric lighting contribution.
            print(f"  Shaft config: {t.o['shaft']}")
            if t.shaft is None:
                print("  [WARN] Volumetric shafts DISABLED")
            else:
                grid = t.shaft[0]
                lit = int(torch.count_nonzero(grid).item())

                print(f"  Shaft grid: {tuple(grid.shape)}")
                print(f"  Lit voxels: {lit:,} / {grid.numel():,}")
                print(f"  Sun direction: {t.sund.tolist()}")

                saved_shaft = t.shaft
                try:
                    t.shaft = None
                    no_shafts = t.render_hits(
                        o, d, rt, tuv
                    ).cpu().numpy()
                finally:
                    t.shaft = saved_shaft

                delta = np.abs(
                    b.astype(np.int16) -
                    no_shafts.astype(np.int16)
                )

                print(f"  Shaft RGB MAE: {delta.mean():.6f}")
                print(f"  Shaft max difference: {delta.max()}")
                print(
                    "  Shaft affected pixels: "
                    f"{100 * np.mean(delta.max(axis=-1) > 0):.4f}%"
                )

                shaft_folder = folder / "shaft_check"
                shaft_folder.mkdir(exist_ok=True)
                sheets(shaft_folder, k, b, no_shafts, hs)
            # <<< RB ADDED FOR VOLUMETRIC LIGHT <<< #
            hm=hit_metrics(t,o,d,ref,rt,tuv); pm=pixel_metrics(a,b)
            # Default conservative review gate: tolerate edge/tie rounding, not widespread image drift.
            passed=(hm['hit_miss']/hm['rays']<=.001 and pm['gt8_pct']<=.5 and pm['mae']<=.5 and hm['reference_invalid']/hm['rays']<=.001 and hm['same_id_large_error']/hm['rays']<=.001)
            row=dict(node=k,xyz=[x,y,z],headings=hs,reference_candidates=frags,torch_visibility_ms=ms_a,optix_visibility_ms=ms_b,torch_shading_ms=shade_a,optix_shading_ms=shade_b,visibility_speedup=ms_a/max(ms_b,1e-9),combined_speedup=(ms_a+shade_a)/max(ms_b+shade_b,1e-9),intersection=hm,image=pm,passed=passed)
            if pairsnap is not None:
                # Compare final Game Gear tile choices with exactly the same frozen tile set.
                pa, pb, ea, epa, na=pairsnap.run(a)
                qa, qb, eb, epb, nb=pairsnap.run(b)
                row['tilefit']={'a_word_diff_pct':float(np.mean(pa!=qa)*100), 'b_word_diff_pct':float(np.mean(pb!=qb)*100), 'reference_dither_error':float(epa.mean()), 'optix_dither_error':float(epb.mean()), 'reference_b_cells':float(na.mean()), 'optix_b_cells':float(nb.mean())}
                print('  Tiles       A/B changed %.3f%% / %.3f%%; dither error %.4f -> %.4f' % (row['tilefit']['a_word_diff_pct'],row['tilefit']['b_word_diff_pct'],row['tilefit']['reference_dither_error'],row['tilefit']['optix_dither_error']))
            records.append(row); sheets(folder,k,a,b,hs)
            print(f'  Visibility  torch {ms_a:9.3f} ms | OptiX {ms_b:9.3f} ms | {row["visibility_speedup"]:7.2f}x')
            print(f'  Shade       torch {shade_a:9.3f} ms | OptiX {shade_b:9.3f} ms | combined {row["combined_speedup"]:.2f}x')
            print(f'  Hits        {hm["hit_miss"]:,} hit/miss disagreements; {hm["different_id"]:,} other IDs ({hm["same_depth_other_id"]:,} same-depth)')
            print(f'  Pixels      MAE {pm["mae"]:.4f}/255 | >8 difference {pm["gt8_pct"]:.4f}% | {"PASS" if passed else "REVIEW"}',flush=True)
            del d,ref,rt,tuv,a,b
            # Save each node report as it completes, including failures.
            result=dict(passed=all(r['passed'] for r in records),complete=len(records)==len(picks),nodes=records,gate=dict(hit_miss_pct=.1,pixels_gt8_pct=.5,mae=.5,reference_invalid_pct=.1,same_id_large_error_pct=.1),timing='Synchronized wall time; one timed run per node; ray generation and scene setup excluded. No hardware counters.')
            tmp=folder/'report.json.tmp'; tmp.write_text(json.dumps(result,indent=2)); tmp.replace(folder/'report.json')
    finally:
        t.fw,t.rt,t.NH=keep
    print('\nA/B report:',folder/'report.json',flush=True)
    return all(r['passed'] for r in records)
