"""Native Windows OptiX bake, with existing WSL GBDK packaging. Run bake_rtx.bat."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace as NS

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
BUILD = HERE / '.rtx_build'
SCENES = {
    'pool': ('e1m1.soup', 'e1m1_poolroom.json', 'pool4', 64, 48),
    'route': ('e1m1_route.soup', 'e1m1_route.json', 'route16', 256, 96),
    'route12': ('e1m1_route.soup', 'e1m1_route12.json', 'route12', 512, 96),
    # Rich's Asylum map (never committed): --asylum-src the extracted AsylumRenderer\assets\Asylum
    # folder the first time; soup and lattice (asylum/lattice.py, with pitch) are made here
    'asylum': ('asylum.soup', 'asylum_outdoor.json', 'asylum_lattice', 256, 96),
}

def require(ok, message):
    if not ok: raise RuntimeError(message)

def stage(text):
    print('\n' + '='*62 + '\n  ' + text + '\n' + '='*62, flush=True)

def digest(p):
    h = hashlib.sha256()
    with open(p, 'rb') as f:
        for b in iter(lambda: f.read(1<<20), b''): h.update(b)
    return h.hexdigest()

def atomic_json(p, value):
    p = Path(p); tmp = p.with_suffix(p.suffix+'.tmp')
    with tmp.open('w', encoding='utf-8') as f:
        json.dump(value, f, indent=2); f.flush(); os.fsync(f.fileno())
    os.replace(tmp, p)

def native_c_tracer():
    override = os.getenv('PANO_TRACE')
    if override: return Path(override).resolve()
    src = ROOT / 'tools/panobake/pano_trace.c'
    require(src.is_file(), f'Missing {src}; install this overlay into the full FEaR tools checkout.')
    BUILD.mkdir(exist_ok=True)
    # Preserve the original C algorithm. Only binary stdout and MSVC build flags differ.
    text = src.read_text(encoding='utf-8')
    require('int main(int argc, char **argv) {' in text, 'pano_trace.c entry point changed; inspect Windows port.')
    text = '#ifdef _WIN32\n#include <io.h>\n#include <fcntl.h>\n#endif\n' + text.replace('int main(int argc, char **argv) {', 'int main(int argc, char **argv) {\n#ifdef _WIN32\n    _setmode(_fileno(stdout), _O_BINARY);\n#endif')
    # FIX: MSVC OpenMP compatibility: hoist loop declarations.
    import re
    text, omp_fixes = re.subn(
        r'^([ \t]*)(#pragma omp parallel for[^\n]*)\n'
        r'[ \t]*for\s*\(\s*int\s+(\w+)\s*=',
        r'\1int \3;\n\1\2\n\1for (\3 =',
        text,
        flags=re.MULTILINE,
    )
    print(f"  MSVC OpenMP compatibility: {omp_fixes} loops patched")
    key = hashlib.sha256(text.encode()).hexdigest()[:16]
    c = BUILD / f'pano_trace_{key}.c'; exe = BUILD / f'pano_trace_{key}.exe'
    if not exe.is_file():
        c.write_text(text, encoding='utf-8')
        subprocess.run(['cl.exe','/nologo','/TC','/std:c11','/O2','/openmp','/fp:precise','/D_CRT_SECURE_NO_WARNINGS',str(c),f'/Fe:{exe}',f'/Fo:{BUILD / (c.stem+".obj")}'], check=True, cwd=BUILD)
    return exe

class Wsl:
    def __init__(self, distro, repo):
        # self.base = ['wsl.exe'] + (['-d', distro] if distro else []) + ['--']
        self.base = ['wsl.exe'] + (['-d', distro] if distro else []) + ['--exec']
        self.repo = repo
    def path(self, p):
        return subprocess.check_output(self.base+['wslpath','-a',str(Path(p).resolve())], text=True, encoding='utf-8').strip()
    def windows(self, p):
        return Path(subprocess.check_output(self.base+['wslpath','-w',p],text=True, encoding='utf-8').strip())
    def root(self):
        if self.repo: return self.repo
        return subprocess.check_output(self.base+['bash','-lc','printf %s "$HOME/fear/FEAR-Z80-Tactician"'],text=True,encoding='utf-8').strip()
    def run(self, args, capture=False):
        cmd = 'set -e; cd '+shlex.quote(self.root())+'; if [ -f "$HOME/mbvenv/bin/activate" ]; then source "$HOME/mbvenv/bin/activate"; fi; '+shlex.join(args)
        if capture:
            p = subprocess.Popen(self.base+['bash','-lc',cmd], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding='utf-8', errors='replace')
            tail = []
            for line in p.stdout:
                print(line, end='', flush=True); tail.append(line); tail=tail[-100:]
            return p.wait(), ''.join(tail)
        subprocess.run(self.base+['bash','-lc',cmd],check=True)

def copy_atomic(src, dst):
    dst = Path(dst); dst.parent.mkdir(parents=True, exist_ok=True)
    temp = dst.with_name(dst.name+'.copying'); shutil.copyfile(src,temp); os.replace(temp,dst)

def prepare(o, wsl):
    soupname, cfgname, seedname, cart, spots = SCENES[o.scene]
    cfg = Path(o.cfg or HERE/'scenes'/cfgname).resolve()
    soup = Path(o.soup or ROOT/'build/meshbake'/soupname).resolve()
    out = Path(o.out or ROOT/'build/meshbake'/f'{o.scene}_rtx').resolve()
    out.mkdir(parents=True,exist_ok=True)
    require(cfg.is_file(),f'Missing configuration: {cfg}')
    require((out/'rtx_manifest.json').is_file() or not any((out/f).exists() for f in ('bake_progress.json','layouts.npy','layouts_b.npy','sample.npy','vocab.npy','palettes.json')), 'Existing non-RTX bake data: choose a new --out directory.')
    if not soup.is_file() and not o.soup:
        try:
            source = wsl.windows(wsl.root()+'/build/meshbake/'+soupname)
            if source.is_file(): print('Copying existing DOOM soup from WSL:',source,flush=True); copy_atomic(source,soup)
        except (OSError, subprocess.CalledProcessError): pass
    if o.scene == 'asylum':
        if not soup.is_file():
            require(bool(o.asylum_src), 'No Asylum soup yet: pass --asylum-src PATH (the extracted AsylumRenderer\\assets\\Asylum folder)')
            stage('Asylum OBJ -> soup')
            subprocess.run([sys.executable,str(HERE/'asylum'/'obj_to_soup.py'),str(Path(o.asylum_src).resolve()),str(soup)],check=True)
        if not (out/'lattice.json').exists() or not (out/'nodes.txt').exists():
            stage('Asylum lattice (walkable area and pitch)')
            try: import numba  # noqa: F401
            except ImportError: subprocess.run([sys.executable,'-m','pip','install','numba'],check=True)
            subprocess.run([sys.executable,str(HERE/'asylum'/'lattice.py'),str(soup),str(cfg),str(out)],check=True)
    if not soup.is_file() and not o.soup and soupname != 'e1m1.soup':
        # Use the project's original door editing tool, never a synthetic mesh.
        base = soup.with_name('e1m1.soup')
        if not base.is_file():
            try:
                source = wsl.windows(wsl.root()+'/build/meshbake/e1m1.soup')
                if source.is_file(): copy_atomic(source,base)
            except (OSError, subprocess.CalledProcessError): pass
        if base.is_file():
            edit = json.loads(cfg.read_text())['soup_edit']
            subprocess.run([sys.executable,str(HERE/'level_edit.py'),edit[0],str(base),str(soup),*edit[1:]],check=True)
    require(soup.is_file(), f'Missing actual DOOM mesh: {soup}. Supply --soup PATH.')
    require(cfg.is_file(),f'Missing configuration: {cfg}')
    require(not (out/'bake_progress.json').exists() or (out/'rtx_manifest.json').exists(), 'Output contains a non-RTX bake. Choose a new --out directory.')
    seed = Path(o.seed).resolve() if o.seed else ROOT/'build/meshbake'/seedname
    if not o.seed:
        names = ([seedname+'x', seedname, seedname+'b'] if o.scene=='route12' else [seedname])
        candidates = [ROOT/'build/meshbake'/n for n in names]
        if not any((p/'nodes.txt').is_file() and (p/'lattice.json').is_file() and (not o.reuse_tiles or ((p/'vocab.npy').is_file() and (p/'palettes.json').is_file())) for p in candidates):
            try: candidates += [wsl.windows(wsl.root()+'/build/meshbake/'+n) for n in names]
            except (OSError,subprocess.CalledProcessError): pass
        seed = next((p for p in candidates if (p/'nodes.txt').is_file() and (p/'lattice.json').is_file() and (not o.reuse_tiles or ((p/'vocab.npy').is_file() and (p/'palettes.json').is_file()))), seed)
    if o.reuse_tiles:
        require((seed/'palettes.json').is_file() and (seed/'vocab.npy').is_file(), f'No trained palette/vocabulary in {seed}; specify --seed or omit --reuse-tiles.')
    require(seed != out or (out/'rtx_manifest.json').exists(),'Seed and output must be separate.')
    if not (out/'lattice.json').exists() or not (out/'nodes.txt').exists():
        if (seed/'lattice.json').is_file() and (seed/'nodes.txt').is_file():
            print('Reusing lattice from',seed,flush=True)
            print('  Assumption: seed was generated from this same mesh and scene configuration.',flush=True)
            for name in ('nodes.txt','map.png','lattice.json'):
                if (seed/name).is_file(): copy_atomic(seed/name,out/name)
        else:
            print('No existing lattice; generating with original WSL lattice tool.',flush=True)
            wsl.run(['python3','-u','tools/meshbake/meshbake.py','lattice',wsl.path(soup),wsl.path(cfg),wsl.path(out)])
    for p in ('nodes.txt','lattice.json'): require((out/p).is_file(),f'Missing {p}')
    return soup,cfg,out,seed,o.cart_mib or cart,o.sample_spots or spots

def signature(soup,cfg,out,o,seed):
    files = [soup,cfg,out/'nodes.txt',out/'lattice.json',HERE/'rtx_bake.py',HERE/'rtx_trace.py',HERE/'torch_trace.py',HERE/'rtx_meshbake.py',HERE/'rtx_native/host.cpp',HERE/'rtx_native/device.cu',HERE/'rtx_native/params.h',HERE/'rtx_smoke.py',ROOT/'tools/panobake/pano_trace.c']
    if os.getenv('PANO_TRACE'): files.append(Path(os.environ['PANO_TRACE']).resolve())
    sky = json.loads(cfg.read_text()).get('sky_image')
    if sky: files.append(cfg.parent/sky)
    if o.reuse_tiles:
        files += [seed/'palettes.json',seed/'vocab.npy']
    return {'version':1,'backend':'optix','scene':o.scene,'files':{str(p):digest(p) for p in files},'tiles':o.tiles,'max_b':o.max_b,'gain':0.05,'reuse_tiles':o.reuse_tiles,'sample_spots':o.sample_spots,'tilefit':o.tilefit,'batch':o.batch,
            **({'areas':[o.areas,o.area_min,o.area_buffer,o.area_shared],'areas_py':digest(HERE/'areas.py')} if o.areas else {})}

def validate_nodes(mb,cfg,out):
    nodes=mb.load_nodes(str(out)); lat=json.loads((out/'lattice.json').read_text()); c=mb.load_cfg(str(cfg))
    require(bool(nodes) and [n[0] for n in nodes]==list(range(len(nodes))), 'nodes.txt IDs must be consecutive, starting at zero')
    require(lat['nodes']==len(nodes) and lat['headings']==c['headings'] and lat['spacing']==c['spacing'], 'Lattice count/headings/spacing mismatch with configuration; choose a matching --seed')
    require(0<=lat['start_node']<len(nodes), 'Invalid start node')
    require(lat['nx']*lat['ny']<1<<24 and max(lat['nx'],lat['ny'])<32768,'Lattice exceeds runtime index range')
    return nodes,lat,c

def bake(o, mb, wsl, soup,cfg,out,seed,cart,spots,nodes,lat,c):
    # Atomic stage completion and strict provenance; no accidental mixing of old backends.
    sig=signature(soup,cfg,out,o,seed); marker=out/'rtx_manifest.json'
    if marker.exists(): require(json.loads(marker.read_text())==sig,'Inputs/options changed since this RTX output was created. Use a NEW --out directory.')
    else:
        require(not any((out/f).exists() for f in ('layouts.npy','layouts_b.npy','sample.npy','vocab.npy','palettes.json')), 'Output contains existing training/bake data without RTX provenance. Use a new --out.')
        atomic_json(marker,sig)
    trainmark=out/'rtx_training.json'
    if trainmark.exists():
        require(json.loads(trainmark.read_text())=={f:digest(out/f) for f in ('palettes.json','vocab.npy')},'Trained assets changed; use a new output directory.')
    else:
        stage('Sample views / palette / tile vocabulary')
        if o.reuse_tiles:
            for f in ('palettes.json','vocab.npy','vocab.json'):
                if (seed/f).is_file(): copy_atomic(seed/f,out/f)
        else:
            mb.sample(NS(soup=str(soup),cfg=str(cfg),out=str(out),nodes=spots,tracer='optix'))
            mb.palette(NS(out=str(out),sun=','.join(map(str,c.get('palette_sun',[])))))
            mb.train(NS(out=str(out),k=o.tiles,views=1500,iters=12,max_flat=24,max_train=200000))
        atomic_json(trainmark,{f:digest(out/f) for f in ('palettes.json','vocab.npy')})
    import numpy as np
    require(0<len(np.load(out/'vocab.npy',mmap_mode='r'))<=384,'Tile vocabulary must have 1–384 entries.')
    prog=out/'bake_progress.json'; done=json.loads(prog.read_text())['nodes_done'] if prog.exists() else 0
    require(0<=done<=len(nodes),'Invalid checkpoint')
    if done and done<len(nodes):
        require(all((out/f).is_file() for f in ('layouts.npy','layouts_b.npy','bake_stats.npy','view_hash.npy')),'Checkpoint incomplete; do not resume.')
    if o.areas and not (out/'areas.npz').is_file():
        import areas as A
        stage(f'Areas: split into up to {o.areas}, their own palettes and tiles')
        area,buf,info=A.split(lat,o.areas,o.area_min,o.area_buffer)
        print(json.dumps(info),flush=True)
        A.draw(lat,area,buf,str(out/'areas.png'))
        A.train(mb,str(cfg),str(soup),str(out),area,buf,o.area_shared)
    hd=c['headings']; start=lat['start_node']*hd
    if done<len(nodes):
        stage(f'OptiX bake | {done:,}/{len(nodes):,} spots complete')
        mb.bake(NS(soup=str(soup),cfg=str(cfg),out=str(out),tracer='optix',device=o.tilefit,gain=.05,max_b=o.max_b,batch=o.batch,limit=o.limit,no_cache=True,keep_truth=list(range(start,start+hd))))
    require(prog.exists(),'Bake produced no progress file.')
    done=json.loads(prog.read_text())['nodes_done']
    if done<len(nodes): print(f'Checkpoint saved: {done}/{len(nodes)}. Rerun same command to resume.'); return False
    stage('Preview')
    mb.preview(NS(out=str(out),views=list(range(start,start+hd,8)),name='sheet.png'))
    return True

REDO_FILES=('nodes.txt','lattice.json','map.png','palettes.json','vocab.npy','vocab.json','layouts.npy','layouts_b.npy',
            'bake_stats.npy','view_hash.npy','bake_progress.json')

def redo(o,mb,wsl):
    """A finished bake (--from) again with a new player shadow: only the spots that
    can see the shadow are traced again (TorchTracer.pshadow_reach, exact: the
    rest render the same), and of their views only those whose pixels changed
    are fitted again. --from is copied to --out first and left as it is."""
    import numpy as np
    require(o.src,'redo needs --from, the finished bake to start from')
    src=Path(o.src).resolve(); cfg=Path(o.cfg or HERE/'scenes'/SCENES[o.scene][1]).resolve()
    out=Path(o.out).resolve(); require(out!=src,'--out must differ from --from')
    soup=Path(o.soup or ROOT/'build/meshbake'/SCENES[o.scene][0]).resolve()
    require(soup.is_file(),f'Missing soup: {soup}')
    nodes0=mb.load_nodes(str(src))
    require(json.loads((src/'bake_progress.json').read_text())['nodes_done']==len(nodes0),'--from is not a finished bake')
    mark=out/'rtx_redo.json'
    if not mark.exists():
        stage(f'Copying {src.name} to {out.name}')
        require(not out.exists() or not any(out.iterdir()),f'{out} is not empty; choose a new --out (or rerun to resume a redo there)')
        out.mkdir(parents=True,exist_ok=True)
        for f in REDO_FILES:
            if (src/f).is_file(): copy_atomic(src/f,out/f)
        nodes,lat,c=validate_nodes(mb,cfg,out)
        stage('Which spots can see the player shadow')
        t=mb.torch_tracer(str(soup),c,(),'optix')
        require(t.ps is not None,'the scene has no -pshadow')
        only=np.nonzero(t.pshadow_reach(np.array(nodes)[:,1:]))[0].tolist()
        start=lat['start_node']
        if start not in only: only.append(start)
        atomic_json(out/'redo_spots.json',{'spots':only})
        atomic_json(mark,{'from':str(src),'cfg':digest(cfg),'spots':len(only)})
    require(json.loads(mark.read_text())['cfg']==digest(cfg),'The scene changed since this redo began; use a new --out')
    nodes,lat,c=validate_nodes(mb,cfg,out)
    only=json.loads((out/'redo_spots.json').read_text())['spots']
    print(f'Redo: {len(only):,} of {len(nodes):,} spots can see the shadow',flush=True)
    stage('OptiX re-bake of those spots')
    hd=c['headings']; start=lat['start_node']*hd
    ok=mb.rebake(NS(soup=str(soup),cfg=str(cfg),out=str(out),tracer='optix',device=o.tilefit,gain=.05,max_b=o.max_b,batch=o.batch,only=only,limit=o.limit))
    if not ok: print('Checkpoint saved. Rerun the same command to resume.'); return 1
    stage('Preview')
    mb.preview(NS(out=str(out),views=list(range(start,start+hd,8)),name='sheet.png'))
    mb._TT.clear()
    if not o.no_pack: pack(o,mb,wsl,cfg,out,o.cart_mib or SCENES[o.scene][3],nodes,lat,c)
    return 0

def pack(o,mb,wsl,cfg,out,cart,nodes,lat,c):
    require(json.loads((out/'bake_progress.json').read_text())['nodes_done']==len(nodes),'Cannot pack partial bake.')
    stage('Pack cartridge / build GG ROM (existing WSL toolchain)')
    from bake_ui import fit_cap, MOTION
    # Use WSL copy of packer/runtime and native Windows output folder via /mnt/...
    target=wsl.path(out); packdir=target+'/pack'; rom=target+'/'+o.scene+'_rtx.gg'
    motion=('doom' if o.scene in ('route12','asylum') else 'classic') if o.motion=='auto' else o.motion
    extra=['--no-steps'] if lat.get('node_pitch') else []
    cmd=['python3','-u','tools/freeroam/pack_persp.py','-',target+'/palettes.json',target,target,packdir,'--cart-mib',str(cart),'--start',str(c['start'][0]),str(-c['start'][1]),str(c['start'][2]),'--walk','128','--strafe','96','--turn','2.6','--sprint','2']+MOTION[motion]+extra
    for attempt in range(4):
        code, tail=wsl.run(cmd,capture=True)
        if code==0: break
        require('data exceeds' in tail and attempt<3,'Packer failed. See output; native bake remains intact.')
        cap,mean_after,mean_before=fit_cap(str(out),2+4*attempt)
        print(f'Cart overflow: cap B patches to {cap} ({mean_before:.1f} -> {mean_after:.1f}/view)')
        mb.trim_b(NS(out=str(out),max_b=cap))
    wsl.run(['env','FR_MAIN=main_fr_persp_gg.c','bash','tools/freeroam/build_freeroam_rom.sh',packdir,rom,str(cart)])
    final=out/(o.scene+'_rtx.gg'); require(final.is_file(),'ROM builder returned but ROM not found')
    print(f'ROM: {final} ({final.stat().st_size/2**20:.1f} MiB)',flush=True)

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('mode',nargs='?',choices=['ab','bake','pack','smoke','redo'],default='ab')
    ap.add_argument('--from',dest='src',help='redo: the finished bake to start from (copied to --out; it stays as it is)')
    ap.add_argument('--asylum-src',help='asylum: the extracted OBJ folder (first run only)')
    ap.add_argument('--scene',choices=SCENES,default='route12'); ap.add_argument('--soup'); ap.add_argument('--cfg'); ap.add_argument('--out'); ap.add_argument('--seed')
    ap.add_argument('--wsl-distro',default=''); ap.add_argument('--wsl-repo',default=os.getenv('FEAR_WSL_REPO',''))
    ap.add_argument('--reuse-tiles',action='store_true'); ap.add_argument('--tiles',type=int,default=360); ap.add_argument('--sample-spots',type=int,default=0)
    ap.add_argument('--cart-mib',type=int,choices=[0,64,128,256,512,1024],default=0); ap.add_argument('--motion',choices=['auto','classic','doom','doom-blend'],default='auto')
    ap.add_argument('--max-b',type=int,default=64); ap.add_argument('--tilefit',choices=['cuda','cpu'],default='cuda'); ap.add_argument('--batch',type=int,default=64); ap.add_argument('--limit',type=int,default=0)
    ap.add_argument('--areas',type=int,default=0,help='split into up to N areas with their own first palette and tiles (0: off)')
    ap.add_argument('--area-min',type=int,default=500,help='areas: fewest spots an area may have')
    ap.add_argument('--area-buffer',type=float,default=60.0,help='areas: world units each side of a border on shared tiles only')
    ap.add_argument('--area-shared',type=int,default=200,help='areas: tiles every area shares (the rest, of 360, are each area\'s own)')
    ap.add_argument('--ab-spots',type=int,default=3); ap.add_argument('--ab-headings',type=int,default=4); ap.add_argument('--skip-ab',action='store_true'); ap.add_argument('--no-pack',action='store_true')
    o=ap.parse_args(); require(sys.platform=='win32','Native Windows Python required.')
    if o.mode=='smoke':
        import rtx_smoke
        sys.argv=[sys.argv[0]]; return rtx_smoke.main()
    require(1<=o.tiles<=384 and 0<=o.max_b<=360 and o.batch>0 and o.limit>=0 and o.ab_spots>0 and o.ab_headings>0 and o.sample_spots>=0,'Invalid numeric option')
    os.chdir(ROOT)
    # These modules are dependencies in the full repository, not the tools-only archive.
    require((ROOT/'tools/freeroam/vocab_probe.py').is_file(),'Missing tools/freeroam/vocab_probe.py. Install overlay in full repo, not standalone archive.')
    import rtx_meshbake as mb
    wsl=Wsl(o.wsl_distro,o.wsl_repo)
    stage('Inputs / provenance')
    if o.mode=='redo':
        return redo(o,mb,wsl)
    soup,cfg,out,seed,cart,spots=prepare(o,wsl); nodes,lat,c=validate_nodes(mb,cfg,out)
    print(f'Soup: {soup}\nScene: {cfg}\nOutput: {out}\nNodes: {len(nodes):,} | headings: {c["headings"]} | cartridge: {cart} MiB')
    if o.mode=='pack':
        require((out/'rtx_manifest.json').is_file(),'No RTX manifest in this output.')
        manifest=json.loads((out/'rtx_manifest.json').read_text())
        for p in (soup,cfg,out/'nodes.txt',out/'lattice.json'):
            require(manifest['files'].get(str(p))==digest(p),f'Pack input differs from completed bake: {p}')
        pack(o,mb,wsl,cfg,out,cart,nodes,lat,c); return 0
    if o.mode=='bake' and not o.no_pack and not o.limit:
        wsl.run(['bash','-c','test -f tools/freeroam/pack_persp.py && test -f tools/freeroam/build_freeroam_rom.sh && test -x "${GBDK:-.toolchain/gbdk}/bin/lcc"'])
    if o.mode=='ab' or not o.skip_ab:
        from rtx_ab import compare
        stage('Actual DOOM mesh | PyTorch versus OptiX')
        t=mb.torch_tracer(str(soup),c,(), 'optix')
        ps=mb.PairSnap(str(seed),.05,o.max_b,mb.pick_device(o.tilefit)) if o.reuse_tiles else None
        passed=compare(t,nodes,lat['start_node'],out/'rtx_ab',o.ab_spots,o.ab_headings,pairsnap=ps)
        del t,ps
        require(passed,'A/B gate failed. Inspect rtx_ab/report.json and PNGs; --skip-ab is an explicit override.')
    if o.mode=='ab': return 0
    complete=bake(o,mb,wsl,soup,cfg,out,seed,cart,spots,nodes,lat,c)
    # Free GPU before WSL packaging.
    mb._TT.clear()
    if complete and not o.no_pack: pack(o,mb,wsl,cfg,out,cart,nodes,lat,c)
    return 0

if __name__=='__main__':
    # Let rtx_meshbake import native_c_tracer without loading a second module instance.
    sys.modules['rtx_bake']=sys.modules[__name__]
    try: sys.exit(main())
    except KeyboardInterrupt: print('\nStopped. Last completed checkpoint remains resumable.'); sys.exit(130)
    except Exception as e: print(f'\n[FAIL] {e}',file=sys.stderr); raise
