#!/bin/bash
# Everything the emulated run needs, in one folder of a WSL / Ubuntu home, with
# no admin rights: Arm's gcc and newlib (unpacked .debs), QEMU 11 built with
# plugins, and cyclebench-m4 (github.com/oreparaz/cyclebench-m4) for its cycle
# table. About 5 minutes and 3 GB. Delete the folder to undo it.
set -e
W=${WIO_EMU:-$HOME/wio-emu}
R=$W/root L=$W/root/usr/lib/x86_64-linux-gnu
mkdir -p "$W"/{debs,apt/lists/partial,apt/cache/archives/partial}
cd "$W/debs"
O="-o Dir::State::Lists=$W/apt/lists -o Dir::Cache=$W/apt/cache"
apt-get $O update > /dev/null
apt-get $O download mtools libglib2.0-dev libglib2.0-dev-bin libcapstone-dev libcapstone4 libpcre3-dev libffi-dev \
    zlib1g-dev libmount-dev libblkid-dev libselinux1-dev libsepol-dev libpcre2-dev \
    gcc-arm-none-eabi binutils-arm-none-eabi libnewlib-dev libnewlib-arm-none-eabi
for d in *.deb; do dpkg -x "$d" "$R"; done
# the unpacked "libx.so" links want the system's own copies
find "$L" -xtype l | while read -r l; do
    t=/usr/lib/x86_64-linux-gnu/$(basename "$(readlink "$l")")
    if [ -e "$t" ]; then ln -sf "$t" "$l"; fi
done
cd "$W"
[ -d qemu ] || git clone -q --depth 1 --branch v11.0.0 https://gitlab.com/qemu-project/qemu.git
if [ ! -d cyclebench ]; then
    git clone -q https://github.com/oreparaz/cyclebench-m4 cyclebench
    git -C cyclebench checkout -q 6de1627eef9e92447386003e6925eb9e1537e75a
fi
[ -d venv ] || { python3 -m venv venv; venv/bin/pip -q install tomli; }
export PKG_CONFIG_LIBDIR=$L/pkgconfig PKG_CONFIG_SYSROOT_DIR=$R PATH=$R/usr/bin:$PATH
mkdir -p qemu/build
cd qemu/build
../configure --python="$W/venv/bin/python3" --target-list=arm-softmmu --without-default-features --enable-system \
    --enable-tcg --enable-plugins --enable-capstone --enable-fdt=internal --disable-werror > conf.log
make -j"$(nproc)" qemu-system-arm > make.log
LD_LIBRARY_PATH=$L ./qemu-system-arm --version | head -1
