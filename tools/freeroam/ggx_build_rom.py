#!/usr/bin/env python3
# Copied from the GG-X source drop (ggx/build_rom.py; only this note added), so
# the ROM build does not depend on where that tree is unpacked. Capacities past
# 64 MiB (128..1024: the 16-bit bank register's reach) are this repo's addition
# and need an emulator build that accepts them.
"""Build a raw GG-X v1 .gg image. Base code and assets are supplied by developer."""
import argparse, hashlib, json
from pathlib import Path
BANK=0x4000
MARKER_OFFSET=0x7fd0
MARKER=b'GGX1-16K-BANKED!'
CAPACITIES=(4,8,16,32,64,128,256,512,1024)
def build(base:bytes, size_mib:int=64, assets=(), replace_marker=False):
    if size_mib not in CAPACITIES: raise ValueError('capacity must be one of %s MiB'%(CAPACITIES,))
    size=size_mib*1024*1024
    if len(base)<0x100 or len(base)>size: raise ValueError('base size outside cartridge capacity')
    image=bytearray(b'\xff')*size;image[:len(base)]=base
    prior=image[MARKER_OFFSET:MARKER_OFFSET+len(MARKER)]
    if prior!=MARKER and any(v not in (0,255) for v in prior) and not replace_marker: raise ValueError('GG-X marker would overwrite data at $7FD0; reserve the region or explicitly use --replace-marker')
    spans=[(0,len(base),'base'),(MARKER_OFFSET,MARKER_OFFSET+len(MARKER),'GG-X marker')]
    manifest=[]
    for bank,offset,data,name in assets:
        if not 0<=bank<size//BANK or not 0<=offset<BANK or not data: raise ValueError('invalid asset bank/offset or empty asset')
        start=bank*BANK+offset;end=start+len(data)
        if end>size: raise ValueError(f'{name}: asset exceeds capacity')
        if start<len(base) or (start<MARKER_OFFSET+len(MARKER) and end>MARKER_OFFSET): raise ValueError(f'{name}: asset overlaps reserved/base region')
        image[start:end]=data;spans.append((start,end,name));manifest.append(dict(name=name,bank=bank,offset=offset,bytes=len(data),crosses_bank=(end-1)//BANK!=bank))
    placed=sorted(spans[2:]);
    for (_,end,name),(start,_,other) in zip(placed,placed[1:]):
        if end>start: raise ValueError(f'{name} overlaps {other}')
    image[MARKER_OFFSET:MARKER_OFFSET+len(MARKER)]=MARKER
    return image,manifest

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('base',type=Path);p.add_argument('output',type=Path);p.add_argument('--size-mib',type=int,choices=CAPACITIES,default=64);p.add_argument('--asset',action='append',nargs=3,metavar=('BANK','OFFSET','FILE'),default=[]);p.add_argument('--replace-marker',action='store_true');a=p.parse_args()
    if a.output.suffix.lower()!='.gg':p.error('output must end in .gg')
    assets=[(int(b,0),int(o,0),Path(f).read_bytes(),f) for b,o,f in a.asset]
    try: image,manifest=build(a.base.read_bytes(),a.size_mib,assets,a.replace_marker)
    except ValueError as e:p.error(str(e))
    a.output.write_bytes(image);a.output.with_suffix('.ggx.json').write_text(json.dumps(dict(format='GG-X v1',capacity_bytes=len(image),sha256=hashlib.sha256(image).hexdigest(),assets=manifest),indent=2)+'\n');print(f'{a.output}: {len(image):,} bytes; {len(image)//BANK} banks')
if __name__=='__main__':main()
