#!/bin/bash
# Compile the player for the Wio's Cortex-M4F with clang: checks it is portable,
# and prints its code size, RAM and the pixel loop. No ARM libc needed.
# usage (WSL): armcheck.sh [function to print]
cd "$(dirname "$0")" || exit 1
t=$(mktemp -d)
echo "float sinf(float);float cosf(float);float atanf(float);float floorf(float);float fabsf(float);" > $t/math.h
printf '#include <stddef.h>\nvoid*memcpy(void*,const void*,size_t);void*memset(void*,int,size_t);\n' > $t/string.h
F="--target=thumbv7em-none-eabihf -mcpu=cortex-m4 -mfloat-abi=hard"
clang $F -ffreestanding -O2 -Wall -Wextra -I$t -S wio_player.c -o $t/p.s && clang $F -c $t/p.s -o $t/p.o && size $t/p.o
sed -n "/^${1:-draw_wall}:/,/fnend/p" $t/p.s
rm -r $t
