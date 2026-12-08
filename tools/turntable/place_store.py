#!/usr/bin/env python3
"""Append the turntable's tile stores to a linked ROM.

The first store starts at the first bank after the highest bank the linker
used, and each further one right after the one before. A store's first bank
number is written into its base byte (in the fixed bank, so its ROM offset
is its address; _tt_store_base unless STORE is given as file:symbol), and
the ROM is padded to a power of two banks.
Usage: place_store.py ROM.gg ROM.noi STORE[:SYMBOL] ..."""
import re
import sys

BANK = 16384


def main():
    rom_p, noi_p = sys.argv[1:3]
    rom = bytearray(open(rom_p, "rb").read())
    stores = [(a.rsplit(":", 1) + ["_tt_store_base"])[:2] for a in sys.argv[3:]]
    sym = {}
    for line in open(noi_p):
        m = re.match(r"DEF (\S+) 0x([0-9A-Fa-f]+)", line)
        if m:
            sym[m.group(1)] = int(m.group(2), 16)
    last = max(int(k[len("l__CODE_"):]) for k, v in sym.items()
               if k.startswith("l__CODE_") and k[len("l__CODE_"):].isdigit() and v)
    base = last + 1
    del rom[base * BANK:]
    rom += b"\xff" * (base * BANK - len(rom))
    at = base
    for path, name in stores:
        store = open(path, "rb").read()
        addr = sym[name]
        assert addr < BANK and rom[addr] == 0xFF, name + " not found as placeholder"
        rom[addr] = at
        rom += store
        at += len(store) // BANK
    nbanks = at - base
    if base + nbanks > 256:
        raise SystemExit("ROM would need %d banks (mapper limit 256)" % (base + nbanks))
    total = 1
    while total < base + nbanks:
        total *= 2
    rom += b"\xff" * (total * BANK - len(rom))
    open(rom_p, "wb").write(rom)
    print("linked banks 0-%d, store banks %d-%d, ROM %d KB (%d banks used of %d)"
          % (last, base, base + nbanks - 1, len(rom) // 1024, base + nbanks, total))


if __name__ == "__main__":
    main()
