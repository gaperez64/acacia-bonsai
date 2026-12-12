#!/bin/bash
# Runs directly on the macos-15 runner (no container) by cibuildwheel,
# once per arch before any wheel is built. Installs GCC 14 (needed for the
# experimental/simd header in the posets subproject, which Apple Clang's
# libc++ does not provide) and compiles Spot from source into /opt/spot_install.
#
# MACOSX_DEPLOYMENT_TARGET=15.0 is forced because Homebrew's libstdc++.6.dylib
# on this runner carries a min-target of 15.0; the wheel must declare the same
# floor so delocate will accept the bundled runtime. Spot's dylib is also built
# at 15.0 for consistency.

set -euo pipefail

repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)

echo "== Installing build dependencies =="
brew install autoconf automake libtool bison flex pkg-config git swig wget curl gcc@14

# bison and flex are keg-only on macOS (avoids shadowing the system tools);
# prepend their Homebrew prefix so Spot's configure uses the current versions.
export PATH="/opt/homebrew/opt/bison/bin:/opt/homebrew/opt/flex/bin:/opt/homebrew/bin:$PATH"
export CC=/opt/homebrew/bin/gcc-14
export CXX=/opt/homebrew/bin/g++-14

# Match Homebrew libstdc++.6.dylib's minimum target so delocate accepts the wheel.
export MACOSX_DEPLOYMENT_TARGET=15.0

# Match Dockerfile.cd; Meson builds the locked OxiDD FFI for each wheel.
curl -sSf https://sh.rustup.rs | sh -s -- -y --profile minimal --default-toolchain 1.91.0
export PATH="$HOME/.cargo/bin:$PATH"
cargo install cbindgen --version 0.29.4 --locked

echo "== Building Spot =="
workdir=$(mktemp -d)
LIBTOOLIZE=glibtoolize bash "$repo/scripts/fetch-spot.sh" "$workdir/spot"
cd "$workdir/spot"
cmp cadical/LICENSE "$repo/LICENSE-CaDiCaL"

# -static-libstdc++ / -static-libgcc embed the GCC runtime into libspot.dylib
# and libbddx.dylib so the wheel has no dynamic dependency on GCC's
# libstdc++.6.dylib or libgcc_s.1.1.dylib, which delocate may not follow
# through @rpath chains correctly.
LDFLAGS="-static-libstdc++ -static-libgcc" \
./configure \
    --prefix=/opt/spot_install \
    --disable-devel \
    --enable-max-accsets=64 \
    --disable-python \
    --disable-static \
    --disable-doxygen
make -j"$(sysctl -n hw.logicalcpu)" DOC_SUBDIR=
sudo make DOC_SUBDIR= install

echo "== Spot installed =="
PKG_CONFIG_PATH=/opt/spot_install/lib/pkgconfig pkg-config --modversion libspot
