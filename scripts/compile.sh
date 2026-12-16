#!/bin/bash
set -euo pipefail

NPROC=$(nproc)

# --- Compile and install Spot ---
cd /opt/acacia-bonsai
spot_version=$(bash scripts/fetch-spot.sh --commit)
spot_prefix=/opt/spot-install-$spot_version
spot_pc=$spot_prefix/lib/pkgconfig
if [[ -f "$spot_prefix/.installed" ]] &&
   PKG_CONFIG_PATH='' PKG_CONFIG_LIBDIR="$spot_pc" pkg-config --exists libspot libbddx; then
    echo "Spot already installed, skipping."
else
    echo "Compiling Spot (using $NPROC cores)..."
    (
        cd "/opt/spot-$spot_version"
        ./configure --prefix="$spot_prefix" --disable-devel --enable-max-accsets=64 --disable-python
        make -j"$NPROC" DOC_SUBDIR=
        make DOC_SUBDIR= install
    )
    touch "$spot_prefix/.installed"
    echo "Spot installed successfully."
fi

export PKG_CONFIG_PATH="$spot_pc${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}"
export LD_LIBRARY_PATH="$spot_prefix/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"

mapfile -t CONFIG_NAMES < <(python3 scripts/acacia-config.py list-group docker_default)
failures=()

meson_args_for_config() {
    local name=$1
    python3 scripts/acacia-config.py meson-args "$name"
}

profile_args=$(python3 scripts/acacia-build.py profile-args normal)
read -r -a setup_args <<< "$profile_args"
read -r -a dependency_args <<< "${ACACIA_DEPENDENCY_ARGS:-}"
setup_args+=("${dependency_args[@]}")

build_identity_for() {
    python3 scripts/acacia-build.py identity "$1" --profile normal --build-dir "$2"
}

for name in "${CONFIG_NAMES[@]}"; do
    build="build_$name"
    if [ -d "$build" ]; then
        if ! identity=$(build_identity_for "$name" "$build") || \
           ! cmp -s <(printf '%s\n' "$identity") "$build/.acacia-config.json"; then
            echo "$build has missing or stale build identity; remove to rebuild." >&2
            failures+=("$name (build identity)")
            continue
        fi
        echo "$build has matching build identity."
    else
        if ! meson_args=$(meson_args_for_config "$name"); then
            failures+=("$name (configuration arguments)")
            continue
        fi
        read -r -a preset_args <<< "$meson_args"
        echo "Building $name..."
        if ! meson setup "$build" "${setup_args[@]}" "${preset_args[@]}"; then
            failures+=("$name (Meson setup)")
            rm -rf "$build"  # so a rerun retries instead of skipping it
            continue
        fi
        if ! identity=$(build_identity_for "$name" "$build"); then
            failures+=("$name (build identity)")
            continue
        fi
        printf '%s\n' "$identity" > "$build/.acacia-config.json"
    fi
    if ! meson compile -C "$build"; then
        failures+=("$name (Meson compile)")
        rm -rf "$build"
        continue
    fi
    echo "$name compiled successfully."
done

if ((${#failures[@]})); then
    echo "Compilation failed: ${failures[*]}" >&2
    exit 1
fi

echo ""
echo "All configurations compiled. Use ./scripts/acacia-bonsai.sh <config> to run."
echo "Tip: snapshot this container to reuse the compiled binaries later, e.g.:"
echo "  docker commit <container> ghcr.io/gaperez64/acacia-bonsai:compiled"
