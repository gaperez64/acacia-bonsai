# Acacia-Bonsai

Acacia-Bonsai decides whether a controller can satisfy a Linear Temporal Logic
(LTL) specification for every input sequence, and can build the controller.
It accepts LTL formulas and TLSF files. Its portfolio includes a safety-game
solver that represents downsets as antichains, as described in the
[TACAS 2023 paper](https://arxiv.org/abs/2204.06079).

## Build

You need GCC with C++23/C23 support, Spot development headers from commit
`7b83019e` on Spot's `next` branch, Meson 1.7+,
Ninja, pkg-config, Zsh, Flex, Bison, Cargo with Rust 1.91+, and cbindgen 0.29.4.
Building the bindings with Meson also requires SWIG and development headers for
the Python interpreter Meson selects. The `acacia-boomslang` package requires
Python 3.13 or later.

Initialize submodules recursively. From the repository root in Bash, build the
CLI and Python module with the first `docker_default` configuration:

```bash
export CARGO_BUILD_JOBS=2
export PKG_CONFIG_PATH=/usr/local/lib/pkgconfig${PKG_CONFIG_PATH:+:$PKG_CONFIG_PATH}
build_dir=${ACACIA_BUILD_DIR:-build}
preset=$(python3 scripts/acacia-config.py list-group docker_default | head -n1)
read -r -a preset_args <<< "$(python3 scripts/acacia-config.py meson-args "$preset")"
meson setup "$build_dir" --buildtype=debug -Dbuild_python=true \
  "${preset_args[@]}" -Dtlsf-tools:cpu=baseline
meson compile -C "$build_dir" -j 2
```

Set `ACACIA_BUILD_DIR` to change the directory. Spot must expose `libspot` and
`libbddx` through pkg-config; adjust `PKG_CONFIG_PATH` for its prefix. On macOS,
use Homebrew GCC for Spot and Acacia-Bonsai, setting `CC`/`CXX` before setup.

Run `bash scripts/fetch-spot.sh /path/to/new/spot` to fetch and bootstrap Spot.
Use `bash scripts/fetch-spot.sh --commit` to print the full pin. Building Spot
from Git requires Autoconf, Automake, Libtool, Bison 3.3 or later and Flex 2.6
or later. Linux packages the libltdl bootstrap sources separately from Libtool.
Install `libltdl-dev` on Debian or Ubuntu and `libtool-ltdl-devel` on Fedora or
AlmaLinux. On macOS, put Homebrew's Bison and Flex ahead of the system tools
and use Homebrew's Libtool for bootstrap.

```bash
export PATH="$(brew --prefix bison)/bin:$(brew --prefix flex)/bin:$PATH"
LIBTOOLIZE=glibtoolize bash scripts/fetch-spot.sh /path/to/new/spot
```

Configure Spot with `--disable-devel --enable-max-accsets=64`. Pass
`DOC_SUBDIR=` to both `make` and `make install` to skip the Emacs-based
documentation build. Spot still uses Perl to generate its manpages.

## Quick start

In the same shell, check whether repeated requests can receive repeated grants:

```bash
"$build_dir/src/acacia-bonsai" -f 'G F req -> G F grant' -i req -o grant
```

The verdict is `REALIZABLE`. `G` means "always" and `F` means "eventually";
`G F req` means requests recur infinitely often. Read TLSF and write an ASCII
AIGER controller with:

```bash
"$build_dir/src/acacia-bonsai" -T examples/realizable.tlsf -s controller.aag
```

`--aiger-mode MODE` selects the controller encoding (default `isop`);
`both+ud` tries both encoders and negated conditions, and `+dc` uses output
don't-cares (see [CLI](docs/cli.md)).

`--aiger-abc on|off` shrinks controllers under `-s` (default `on` with ABC, `off` otherwise).
It gets at most 5 s and 25% of the remaining invocation time (5 s without a
deadline). Staging and payloads use at most 1/16 of the child's memory cap,
bounded above by 32 MiB; any failure retains Spot's controller.

## Guides

- [CLI](docs/cli.md): inputs, verdicts, exit codes, controllers and solver arms.
  `UNREALIZABLE` returns status 1, which matters in scripts using `set -e`.
- [Python](docs/python.md): import `acacia_boomslang`, solve a bounded safety game
  and inspect its region.
- [Docker](Docker/README.md): CLI source image and Boomslang notebooks.
- [Configuration](docs/configuration.md): compile-time presets and runtime options.
  Read current shipping choices with
  `python3 scripts/acacia-config.py list-group docker_default`.
- [Benchmarks](benchmarking/README.md): local runs and measurement gates;
  [results](benchmarking/RESULTS.md) records comparisons. Use matched release
  builds for performance work.

## Citing

```bibtex
@inproceedings{CadilhacPerez2023,
  author = {Michaël Cadilhac and Guillermo A. Pérez},
  title = {Acacia-Bonsai: A Modern Implementation of Downset-Based LTL Realizability},
  booktitle = {TACAS},
  year = {2023},
  pages = {192--207},
  doi = {10.1007/978-3-031-30820-8_14}
}
```

Licensed under [GPLv3](LICENSE). See the [changelog](CHANGELOG.md) for releases
and [CLAUDE.md](CLAUDE.md) for repository conventions.
