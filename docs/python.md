# Python bindings

Build with `-Dbuild_python=true` as shown in the [README](../README.md#build).
The `acacia-boomslang` distribution provides the `acacia_boomslang` module.
Replace `/path/to/python` with the interpreter path Meson reported when
configuring the bindings. You can find it in the build directory's
`meson-logs/meson-log.txt`. From the repository root in Bash, add the module
directory to `PYTHONPATH` and test the import.

```bash
build_dir=${ACACIA_BUILD_DIR:-build}
binding_python='/path/to/python'
export PYTHONPATH="$(realpath "$build_dir")/src/python${PYTHONPATH:+:$PYTHONPATH}"
"$binding_python" -c 'import acacia_boomslang'
```

If Spot's shared libraries are outside the loader's search path, add their
directory to `LD_LIBRARY_PATH` on Linux or `DYLD_LIBRARY_PATH` on macOS.
Spot's Python package is optional for the example below. Notebooks that import
`spot` need its Python bindings for the same interpreter. Add their
site-packages directory to `PYTHONPATH` if needed.

If the build should match the shipping preset, check its Meson options against
the first `docker_default` entry.

```bash
"$binding_python" tests/check-python-preset.py "$build_dir"
```

## Solve a bounded safety game

The Python API exposes the automaton and safety-game solver. Pass the negated
LTL specification to `create_twa` to build its universal co-Büchi automaton. The
CLI negates it for you.

```bash
"$binding_python" - <<'PY'
import acacia_boomslang as ab

game = ab.create_twa('!(G F req -> G F grant)', ['req'], ['grant'])
k = 2
ab.preprocess_aut_standard(game, k_max=k)
ab.set_bool_thresh_no_bool_states(game, k_max=k)
result = ab.solve_acacia_safety_game(game, k_max=k, k_min=k, k_inc=1)
print('Found a winning region:', result.is_real())
if result.is_real():
    region = result.get_winning_region()
    print('Initial state is winning:', region.contains(ab.get_initial_state(game)))
PY
```

Both lines print `True`. The bound `k` limits visits to accepting states in the
automaton. A winning region at a finite bound proves realizability. `is_real()`
returning `False` means this bounded search found no winning region; it does not
prove LTL unrealizability. Use the [CLI](cli.md) for its portfolio of decision
procedures.

## Run the examples

These scripts use the same module path:

```bash
"$binding_python" python_examples/example_real.py
"$binding_python" python_examples/example_unreal.py
"$binding_python" python_examples/example_ucb_builder.py
"$binding_python" python_examples/example_simulate.py auto
```

`example_real.py` prints a winning region. `example_unreal.py` demonstrates a
bounded search with no winning region. `example_ucb_builder.py` shows state
vectors and their successors. `example_simulate.py auto` takes eight steps using
winning outputs; omit `auto` to choose inputs and outputs interactively.

## Notebooks

Jupyter examples: [controller
simulation](../python_examples/example_simulate.ipynb) and [UCB
helper](../python_examples/example_ucb_builder.ipynb). The [grid-world
notebook](../python_examples/example_shield_rl.ipynb) shows the model, its LTL
properties, and their automata. Local notebooks also need Jupyter, Spot's Python
bindings, and Graphviz. The [Boomslang
image](../Docker/README.md#use-python-notebooks) includes them.

## Game semantics

The Python bindings and the CLI's raw LTL mode use Mealy semantics. In each
round the environment chooses the inputs, then the controller chooses its
outputs knowing only past and current inputs. With input `z` and output `a`,
the controller can satisfy `G(a <-> z)` by copying the input. It cannot
guarantee `G(a & z)`. Pass disjoint input and output lists that cover every
proposition in the formula.

Version 2.9.0 fixed a bug that let the bindings treat an input as a controller
choice and incorrectly report a formula as realizable
([#393](https://github.com/gaperez64/acacia-bonsai/issues/393)). If you rely
on an analysis from an earlier version, including one used to build a
grid-world shield, rerun it with 2.9.0 or later.

## Packaged builds

Source and wheel builds resolve the first `docker_default` preset at build time.
The selected downset implementation and other compiled components are fixed when
the package is built.

Wheel builds use Meson's release build type with optimization level 3, keep
`acacia_compiler_profile=debug`, and set `tlsf-tools:cpu=baseline`. This avoids
the local release profile's CPU-specific flags. The preset's `native` SIMD width
then follows the compiler's target ABI. The wheel contains the Python module; it
does not install the CLI.
