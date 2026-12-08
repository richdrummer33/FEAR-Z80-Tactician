#!/usr/bin/env python3
"""Append the turntable's tile store to a linked ROM.

The store starts at the first bank after the highest bank the linker used.
Its bank number is written into the ROM's tt_store_base byte (in the fixed
bank, so its ROM offset is its address), and the ROM is padded to a power
of two banks. Usage: place_store.py ROM.gg ROM.noi tt_store.bin"""
import re
import sys

BANK = 16384


def main():
    rom_p, noi_p, store_p = sys.argv[1:4]
    rom = bytearray(open(rom_p, "rb").read())
    store = open(store_p, "rb").read()
    sym = {}
    for line in open(noi_p):
        m = re.match(r"DEF (\S+) 0x([0-9A-Fa-f]+)", line)
        if m:
            sym[m.group(1)] = int(m.group(2), 16)
    last = max(int(k[len("l__CODE_"):]) for k, v in sym.items()
               if k.startswith("l__CODE_") and k[len("l__CODE_"):].isdigit() and v)
    base = last + 1
    nbanks = len(store) // BANK
    addr = sym["_tt_store_base"]
    assert addr < BANK and rom[addr] == 0xFF, "tt_store_base not found as placeholder"
    if base + nbanks > 256:
        raise SystemExit("ROM would need %d banks (mapper limit 256)" % (base + nbanks))
    rom[addr] = base
    del rom[base * BANK:]
    rom += b"\xff" * (base * BANK - len(rom))
    rom += store
    total = 1
    while total < base + nbanks:
        total *= 2
    rom += b"\xff" * (total * BANK - len(rom))
    open(rom_p, "wb").write(rom)
    print("linked banks 0-%d, store banks %d-%d, ROM %d KB (%d banks used of %d)"
          % (last, base, base + nbanks - 1, len(rom) // 1024, base + nbanks, total))


if __name__ == "__main__":
    main()
