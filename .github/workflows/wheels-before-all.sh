#!/bin/bash
# Run inside the manylinux_2_28 container by cibuildwheel, once per arch
# before any wheel is built. Installs the build toolchain needed for the
# acacia-boomslang wheel (SWIG, GCC 14 for C++23) and compiles Bison and Spot
# from source into /usr/local and /opt/spot_install. The Spot prefix matches what
# python-test.yml and Dockerfile.boomslang use so PKG_CONFIG_PATH stays
# consistent across the project.
#
# Spot's Python bindings are disabled here: the wheel bundles libspot.so
# via auditwheel and exposes only the acacia-bonsai SWIG module; Spot's
# own pyspot is a separate PyPI package ("spot").

set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

echo "== Installing build dependencies =="
yum install -y --setopt=install_weak_deps=False \
    autoconf automake libtool libtool-ltdl-devel bison flex \
    git swig wget curl xz \
    gcc-toolset-14 gcc-toolset-14-gcc gcc-toolset-14-gcc-c++

# Use GCC 14 for both Spot and the wheel compilation — the acacia-bonsai
# tree is C++23 and the wheel's extension_module pulls in project headers.
# shellcheck disable=SC1091
source /opt/rh/gcc-toolset-14/enable
export CC=gcc
export CXX=g++

# Match Dockerfile.cd; Meson builds the locked OxiDD FFI for each wheel.
curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.91.0
export PATH="$HOME/.cargo/bin:$PATH"
cargo install cbindgen --version 0.29.4 --locked

workdir=$(mktemp -d)
cd "$workdir"

# AlmaLinux 8's Bison 3.0.4 cannot handle tlsf-tools' parse.error detailed.
echo "== Building Bison 3.8.2 =="
wget -q https://ftp.gnu.org/gnu/bison/bison-3.8.2.tar.xz
echo "9bba0214ccf7f1079c5d59210045227bcf619519840ebfa80cd3849cff5a5bf2  bison-3.8.2.tar.xz" | sha256sum -c -
tar -xf bison-3.8.2.tar.xz
cd bison-3.8.2
./configure --prefix=/usr/local
make -j"$(nproc)"
make install
export PATH="/usr/local/bin:$PATH"

echo "== Building Spot =="
bash "$repo/scripts/fetch-spot.sh" "$workdir/spot"
cd "$workdir/spot"
cmp cadical/LICENSE "$repo/LICENSE-CaDiCaL"

./configure \
    --prefix=/opt/spot_install \
    --disable-devel \
    --enable-max-accsets=64 \
    --disable-python \
    --disable-static \
    --disable-doxygen
make -j"$(nproc)" DOC_SUBDIR=
make DOC_SUBDIR= install

echo "/opt/spot_install/lib" > /etc/ld.so.conf.d/spot.conf
/sbin/ldconfig

echo "== Spot installed =="
pkg-config --modversion libspot
