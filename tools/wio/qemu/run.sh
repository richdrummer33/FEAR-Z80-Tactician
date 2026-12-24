#!/bin/bash
# usage (WSL): run.sh ROOM OUT FLASH_COST LCD_HZ SD_BYTES_PER_S SD_JUMP_US WALK KEEP_EVERY
# Build the player for a Cortex-M4 and walk OUT/tour.bin in it. Leaves OUT/m4.bin
# (one record a picture), OUT/cost.txt (cycles by instruction) and OUT/wio.elf.
set -e
H=$(cd "$(dirname "$0")" && pwd)
W=${WIO_EMU:-$HOME/wio-emu}
R=$W/root/usr
export PATH=$R/bin:$PATH LD_LIBRARY_PATH=$R/lib/x86_64-linux-gnu
export PKG_CONFIG_LIBDIR=$R/lib/x86_64-linux-gnu/pkgconfig PKG_CONFIG_SYSROOT_DIR=$W/root
ROOM=$(realpath "$1") OUT=$(realpath "$2")
T=$(mktemp -d); trap 'rm -r "$T"' EXIT
C="-mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard"
LIB=$(ls -d $R/lib/arm-none-eabi/newlib/thumb/v7e-m+fp/hard)
arm-none-eabi-gcc $C -std=gnu99 -O2 -g -Wall -Wextra -isystem $R/include/newlib -c "$H/../wio_player.c" -o $T/wio_player.o
arm-none-eabi-gcc $C -std=gnu99 -O2 -g -Wall -Wextra -isystem $R/include/newlib -c "$H/m4_board.c" -o $T/m4_board.o
arm-none-eabi-gcc $C -nostartfiles -T "$H/link.ld" -Wl,--gc-sections -L$LIB $T/m4_board.o $T/wio_player.o -lm -lc -lgcc -o $T/wio.elf
arm-none-eabi-size $T/wio.elf
gcc -shared -fPIC -O2 -Wall -Wextra -I"$W/cyclebench/plugin" $(pkg-config --cflags glib-2.0) \
    "$H/m4_cycles.c" "$W/cyclebench/plugin/m4_timing.c" -o $T/m4.so
at() { echo 0x$(arm-none-eabi-nm $T/wio.elf | awk -v s="$1" '$3 == s {print $1}'); }
ln -s "$ROOM/sd.bin" "$OUT/tour.bin" $T/
cd $T
$W/qemu/build/qemu-system-arm -M mps2-an386 -display none -monitor none -serial none -no-reboot \
    -semihosting-config "enable=on,target=native,arg=wio,arg=$4,arg=$5,arg=$6,arg=$7,arg=$8" \
    -device loader,file="$ROOM/flash.bin",addr=0x21000000,force-raw=on \
    -plugin "./m4.so,hal=$(at hal_start)-$(at hal_end),player=$(at player_start)-$(at player_end),trap=$(at clock_trap),clock=$(at cycles),flash=$3,out=cost.txt" \
    -kernel wio.elf
grep -v '^#' cost.txt | awk '{print "0x"$1}' | arm-none-eabi-addr2line -f -i -a -e wio.elf > lines.txt
cp m4.bin cost.txt lines.txt wio.elf "$OUT/"
