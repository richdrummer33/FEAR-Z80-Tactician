"""Build the real Wio Terminal's program, and try it on a pretend one.

    python device.py ROOM          make ROOM/device/{WIO.BIN, wio_player.uf2, wio_check.uf2}
    python device.py ROOM --test   also run both programs on wio_model.c, against a FAT32 card

ROOM is a folder from wio_pack.py. WIO.BIN is its sd.bin: copy it onto a freshly
formatted FAT32 card before anything else. All of it derives from the Doom WAD:
never commit or publish it.
"""
import json
import os
import struct
import subprocess
import sys

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import m4_sim  # noqa: E402
import wio_sim as sim  # noqa: E402

BASE, FAMILY = 0x4000, 0x55114460          # behind the bootloader; Microsoft's UF2 number for the SAMD51


def uf2(data):
    data += b"\xff" * (-len(data) % 8192)   # whole flash blocks
    n = len(data) // 256
    return b"".join(struct.pack("<8I", 0x0A324655, 0x9E5D5157, 0x2000, BASE + i * 256, 256, i, n, FAMILY)
                    + data[i * 256:i * 256 + 256] + bytes(220) + struct.pack("<I", 0x0AB16F30) for i in range(n))


def bash(cmd):
    r = subprocess.run(["wsl.exe", "-e", "bash", "-c", cmd], capture_output=True, text=True)
    print((r.stdout + r.stderr).strip())
    if r.returncode:
        raise SystemExit("failed")
    return r.stdout


def card_image(size, d):
    """Shell lines that make a real FAT32 card image, $DISK: a partition, some other files in the way, then ours."""
    return """P=$HOME/wio-emu/root/usr/bin; export DISK=$(mktemp -p $HOME/wio-emu XXXX.img); trap 'rm $DISK $DISK.v $DISK.f' EXIT
        S=$(( (%d >> 20) + 200 )); [ $S -lt 600 ] && S=600
        truncate -s ${S}M $DISK.v; /usr/sbin/mkfs.vfat -F 32 -s 8 $DISK.v >/dev/null
        head -c 70000 /dev/urandom > $DISK; for n in a-long-file-name.txt two.bin; do $P/mtools -c mcopy -i $DISK.v $DISK ::$n; done
        $P/mtools -c mcopy -i $DISK.v '%s/WIO.BIN' ::WIO.BIN
        truncate -s 1M $DISK; printf '\\x00\\x20\\x21\\x00\\x0c\\xfe\\xff\\xff\\x00\\x08\\x00\\x00\\x00\\x00\\x40\\x00' | dd of=$DISK bs=1 seek=446 conv=notrunc 2>/dev/null
        printf '\\x55\\xaa' | dd of=$DISK bs=1 seek=510 conv=notrunc 2>/dev/null; cat $DISK.v >> $DISK
        # and a small one with no partition table, its file's second link pointing elsewhere
        truncate -s 70M $DISK.f; /usr/sbin/mkfs.vfat -F 32 -s 2 $DISK.f >/dev/null;
        head -c 9000 /dev/urandom > $DISK.t; $P/mtools -c mcopy -i $DISK.f $DISK.t ::WIO.BIN; rm $DISK.t
        printf '\\x09' | dd of=$DISK.f bs=1 seek=$((32*512+16)) conv=notrunc 2>/dev/null
        """ % (size, d)


def main():
    room, test = sys.argv[1], "--test" in sys.argv
    D = os.path.join(room, "device")
    os.makedirs(D, exist_ok=True)
    J = json.load(open(os.path.join(room, "spots.json")))
    x, y, yaw = J["start"]
    size = os.path.getsize(os.path.join(room, "sd.bin"))
    with open(os.path.join(D, "wio.idx"), "wb") as f:
        f.write(struct.pack("<3fI", x - J["x0"], y - J["y0"], int(yaw / 360 * 65536), size))
        f.write(open(os.path.join(room, "flash.bin"), "rb").read())
    card = os.path.join(D, "WIO.BIN")
    if not os.path.exists(card) or not os.path.samefile(card, os.path.join(room, "sd.bin")):
        if os.path.exists(card):
            os.remove(card)
        os.link(os.path.join(room, "sd.bin"), card)
    tour = [(s / 4, b) for s, b in sim.TOUR]           # the model is slow: a quarter of the walk
    if test:
        for name, legs in (("p", tour), ("c", [(1, 0), (0.5, sim.UP), (0.5, sim.A), (1.5, 128 | sim.RIGHT)])):
            open(os.path.join(D, "tour_%s.bin" % name), "wb").write(
                bytes(12) + b"".join(struct.pack("<2I", round(s * 1000), b) for s, b in legs))
        open(os.path.join(D, "ms.txt"), "w", newline="\n").write(str(round(sum(s for s, _ in tour) * 1000)))
    d = m4_sim.wsl(D)
    said = bash("set -e; " + (card_image(size, d) if test else "") + "\nbash '%s' '%s' %s" % (m4_sim.wsl(os.path.join(HERE, "build.sh")), d, "run" if test else ""))
    for n in ("player", "fast", "check"):
        b = open(os.path.join(D, n + ".bin"), "rb").read()
        assert BASE + len(b) <= 512 * 1024 and struct.unpack("<2I", b[:8])[0] == 0x20030000
        open(os.path.join(D, "wio_%s.uf2" % n), "wb").write(uf2(b))
        print("wio_%s.uf2: %.1f KB of the chip's 496 used" % (n, len(b) / 1024))
    if not test:
        return
    # a block that is always wrong and a card read too soon must stop with a message, the rest must not
    for n, code in dict(player=0, fast=0, flips=0, check=0, engine=0, pieces=0, nocard=0, bad=95, early=95).items():
        assert "%s exit %d" % (n, code) in said, n
    from PIL import Image
    w = sim.Wio(room)
    w.d.wio_slide(1)
    for name in ("player", "fast", "flips"):
        os.replace(os.path.join(D, "model_%s.bin" % name), os.path.join(D, "m4.bin"))
        fr, e = m4_sim.read(D)
        same = []
        for f in fr:
            if f["kept"]:
                same.append(m4_sim.compare(w, J, f))
        slid = sum(b < 0.98 for _, b in same)            # pictures that slid on the way
        same = [a for a, _ in same]
        print("%s on the pretend Wio: %d pictures in %.1f s, %d compared with the PC's, %.4f%% of pixels equal in the worst; "
              "%d tiles from the card, %d errors, %d blocks bent and %d read again, stack %d bytes, picture after %.0f ms"
              % (name, len(fr), e["us"] / 1e6, len(same), 100 * min(same), e["tiles"], fr[-1]["errors"], e["lcd_us"], e["sd_us"], e["stack"], e["init_us"] / 1000))
        print("  %d of them slid while they were drawn" % slid)
        assert slid > 3 and min(same) > 0.99 and fr[-1]["errors"] == 0 and len(same) > 10
        assert e["lcd_us"] == e["sd_us"] and (e["sd_us"] > 0) == (name == "flips")
    out = []
    for name in ("check", "engine", "pieces", "nocard", "bad", "early"):
        v = np.fromfile(os.path.join(D, "model_%s.bin" % name), "<u2", 76800).reshape(320, 240).T.byteswap()
        out.append(np.stack([(v >> 11) * 255 // 31, (v >> 5 & 63) * 255 // 63, (v & 31) * 255 // 31], -1).astype(np.uint8))
    Image.fromarray(np.vstack([np.hstack(out[:3]), np.hstack(out[3:])])).save(os.path.join(D, "check.png"))


if __name__ == "__main__":
    main()
