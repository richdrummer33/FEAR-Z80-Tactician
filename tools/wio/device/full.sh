#!/bin/bash
# usage (WSL): full.sh DIR OUT JOBS NAME:PROGRAM:MS:KIND ...      (full_sim.py calls it, with DISK set)
# The whole program, drivers and all, on the pretend Wio of wio_model.c, its own
# instructions counted by qemu/m4_cycles.c. PROGRAM: player (LCD at 25 MHz) or fast
# (50). Each NAME is a folder in OUT with start.bin and path.bin or tour.bin; it gets
# model.bin, cost.txt and, for a path, strips.bin.
set -e
H=$(cd "$(dirname "$0")" && pwd)
W=${WIO_EMU:-$HOME/wio-emu}
R=$W/root/usr
export PATH=$R/bin:$PATH LD_LIBRARY_PATH=$R/lib/x86_64-linux-gnu
export PKG_CONFIG_LIBDIR=$R/lib/x86_64-linux-gnu/pkgconfig PKG_CONFIG_SYSROOT_DIR=$W/root
export D=$(realpath "$1") OUT=$(realpath "$2") QEMU=$W/qemu/build/qemu-system-arm FLASH=${FLASH:-10}
export T=$(mktemp -d); trap 'rm -r "$T"' EXIT
C="-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -std=gnu99 -O2 -g -Wall -Wextra -ffunction-sections -isystem $R/include/newlib"
LIB="-L$(ls -d $R/lib/arm-none-eabi/newlib/thumb/v7e-m+fp/hard) -lm -lc -lgcc"
M="-DWIO_MODEL -Dmain=wio_main"
cd $T
arm-none-eabi-gcc $C -c $H/../wio_player.c -o wio_player.o &
arm-none-eabi-gcc $C -Wa,-I"$D" -c $H/index.S -o index.o &
arm-none-eabi-gcc $C $M -c $H/wio_board.c -o m_player_25.o &
arm-none-eabi-gcc $C $M -DLCD_BAUD=0 -c $H/wio_board.c -o m_player_50.o &
arm-none-eabi-gcc $C $M -c $H/wio_main.c -o m_player_main.o &
arm-none-eabi-gcc $C -DWIO_MODEL -c $H/wio_model.c -o m4_model.o &
gcc -shared -fPIC -O2 -I"$W/cyclebench/plugin" $(pkg-config --cflags glib-2.0) $H/../qemu/m4_cycles.c "$W/cyclebench/plugin/m4_timing.c" -o m4.so &
wait
arm-none-eabi-gcc $C -nostartfiles -T $H/../qemu/link.ld -Wl,--gc-sections m4_model.o m_player_main.o m_player_25.o wio_player.o index.o $LIB -o player.elf
arm-none-eabi-gcc $C -nostartfiles -T $H/../qemu/link.ld -Wl,--gc-sections m4_model.o m_player_main.o m_player_50.o wio_player.o index.o $LIB -o fast.elf
run() {
    IFS=: read name prog ms kind <<< "$1"
    at() { echo 0x$(arm-none-eabi-nm $T/$prog.elf | awk -v s="$1" '$3 == s {print $1}'); }
    mkdir -p $T/$name; cd $T/$name
    # the index begins with the start place: this walk's own
    python3 -c "
import sys
e, i, s = (open(f, 'rb').read() for f in sys.argv[1:4])
assert e.count(i[:64]) == 1 and len(s) == 12
open('wio.elf', 'wb').write(e.replace(i[:64], s + i[12:64]))" $T/$prog.elf "$D/wio.idx" "$OUT/$name/start.bin"
    ln -s "$DISK" disk.img
    for f in path.bin tour.bin; do [ ! -e "$OUT/$name/$f" ] || ln -s "$OUT/$name/$f" $f; done
    [ -e tour.bin ] || head -c 12 /dev/zero > tour.bin
    timeout ${LIMIT:-600} $QEMU -M mps2-an386 -display none -monitor none -serial none -no-reboot \
        -semihosting-config "enable=on,target=native,arg=wio,arg=$ms,arg=$kind" \
        -plugin "$T/m4.so,hal=$(at hal_start)-$(at hal_end),player=$(at player_start)-$(at player_end),trap=$(at clock_trap),clock=$(at cycles),flash=$FLASH,out=cost.txt" \
        -kernel wio.elf && r=0 || r=$?
    echo "$name exit $r"
    for f in model.bin cost.txt strips.bin; do [ ! -e $f ] || cp $f "$OUT/$name/"; done
}
export -f run
printf '%s\n' "${@:4}" | xargs -P "$3" -I{} bash -c 'run {}'
