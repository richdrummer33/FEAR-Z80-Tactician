#!/bin/bash
# usage (WSL): build.sh DIR [run]
# DIR holds wio.idx (device.py makes it). Leaves player, fast (the player with the LCD
# at 50 MHz, not 25) and check there, .elf and .bin; with "run", also runs them on the
# pretend Wio with DIR's tours, and check with a card in pieces and with none.
set -e
H=$(cd "$(dirname "$0")" && pwd)
W=${WIO_EMU:-$HOME/wio-emu}
R=$W/root/usr
export PATH=$R/bin:$PATH LD_LIBRARY_PATH=$R/lib/x86_64-linux-gnu
D=$(realpath "$1")
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
C="-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard -std=gnu99 -O2 -g -Wall -Wextra -ffunction-sections -isystem $R/include/newlib"
LIB="-L$(ls -d $R/lib/arm-none-eabi/newlib/thumb/v7e-m+fp/hard) -lm -lc -lgcc"
cc() { arm-none-eabi-gcc $C "$@"; }
cd $T
cc -c $H/../wio_player.c -o wio_player.o &
cc -Wa,-I"$D" -c $H/index.S -o index.o &
cc -c $H/wio_board.c -o board.o & cc -DLCD_BAUD=0 -c $H/wio_board.c -o fast.o & cc -c $H/wio_main.c -o main.o & cc -DWIO_CHECK -c $H/wio_main.c -o check.o &
M="-DWIO_MODEL -Dmain=wio_main"
cc $M -c $H/wio_board.c -o m_board.o & cc $M -DLCD_BAUD=0 -c $H/wio_board.c -o m_fast.o & cc $M -c $H/wio_main.c -o m_main.o & cc $M -DWIO_CHECK -c $H/wio_main.c -o m_check.o &
cc $M -DSD_LATE=0 -c $H/wio_board.c -o m_early.o &
cc -DWIO_MODEL -c $H/wio_model.c -o m4_model.o &
wait
for p in main:player:board main:fast:fast check:check:board check:early:early; do
    IFS=: read m n b <<< $p
    i=index.o; [ $m = check ] && i=               # nothing of the room's in the hardware check
    [ $n = early ] ||                           # the card read half a clock after it sends: only to see it fail
    arm-none-eabi-gcc $C -nostartfiles -T $H/link.ld -Wl,--gc-sections $m.o $b.o wio_player.o $i $LIB -o $n.elf
    [ $n = early ] || arm-none-eabi-objcopy -O binary $n.elf $n.bin
    arm-none-eabi-gcc $C -nostartfiles -T $H/../qemu/link.ld -Wl,--gc-sections m4_model.o m_$m.o m_$b.o wio_player.o $i $LIB -o m_$n.elf
done
arm-none-eabi-size player.elf check.elf m_player.elf
cp {player,fast,check}.{elf,bin} "$D/"
[ "$2" = run ] || exit 0
ms=$(cat "$D/ms.txt")
run() {     # name, program, ms, kind, card
    mkdir run_$1; [ -z "$5" ] || ln -s "$5" run_$1/disk.img; ln -s "$D/tour_${4:0:1}.bin" run_$1/tour.bin
    (cd run_$1 && timeout ${LIMIT:-150} $W/qemu/build/qemu-system-arm -M mps2-an386 -display none -monitor none -serial none -no-reboot \
        -semihosting-config "enable=on,target=native,arg=wio,arg=$3,arg=$4" -kernel ../m_$2.elf && r=0 || r=$?; echo "$1 exit $r after $SECONDS s"); cp run_$1/model.bin "$D/model_$1.bin"; }
run player player $ms p "$DISK" & run fast fast $ms p "$DISK" & run check check 3000 c "$DISK" &
run pieces check 400 c "$DISK.f" & run nocard check 400 c "" &
run flips player $ms pf "$DISK" & run bad check 1500 cb "$DISK" & run engine check 3000 ce "$DISK" & run early early 400 c "$DISK" &
wait
