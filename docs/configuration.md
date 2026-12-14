# Presets and runtime options

A preset selects components when you compile: downset storage, automaton
preprocessing, search support, and a default portfolio. Runtime flags choose
among the components that build contains.

`--oracle-layout grouped|scan` selects the sparse search and verifier layout;
`grouped` is the default.

## Inspect a preset

From the repository root:

```bash
python3 scripts/acacia-config.py validate
python3 scripts/acacia-config.py list-group docker_default
python3 scripts/acacia-config.py list-presets --long
python3 scripts/acacia-config.py list-presets --unique
preset=$(python3 scripts/acacia-config.py list-group docker_default | head -n1)
python3 scripts/acacia-config.py show "$preset" --describe
python3 scripts/acacia-config.py meson-args "$preset"
```

`docker_default` lists the configurations accepted by the Docker wrappers. Its
first entry is also the Python build default. Names such as `best_…` are
historical labels. The first preset has seven arms. The second differs only in
`default_arms`, replacing `both:symcount:spot` with `real:small:forward` and
`unreal:automaton:forward` for a total of eight. The third preset uses the
backward solver and the fourth has six arms, including the GR(1) worker.
`list-presets --unique` lists one name for each distinct set of component
options, ignoring the label used to record its origin.

[acacia-options.json](../config/acacia-options.json) defines the options;
[acacia-presets.json](../config/acacia-presets.json) defines presets and groups.
Use `meson-args` to translate a preset into build options, as in the [build
instructions](../README.md#build). Use a fresh build directory when changing
compiler, compile profile, or native file. The build wrappers reject directories
whose recorded build identity no longer matches.

The first two `docker_default` presets use
`unreal:formula:spot-guarded-sparse:closure-recurrence`, with candidate mode
`fallback` and `low` effort for fallback translation through `frozen-graph`.
They set `acacia_default_candidate_mode=fallback`; the option's general default
is `only`. `--candidate-mode only|fallback` overrides the build default
globally. During synthesis (`-s`), the default formula arm uses `frozen-graph`.
Explicit closure-provider selections remain decision-only.

## Compile profiles

| Profile | Settings | Use |
|---|---|---|
| `debug` | Debug build, no local release flags | Examples, debugging, tests |
| `normal` | Release build, optimization 3, LTO, local CPU flags | Local performance measurements |
| `checked` | Debug-optimized build, no LTO, assertions enabled | Larger correctness suites |
| `lowmem` | Optimization 0, no LTO, one compile job by default | Builds with limited memory |

[acacia-build.py](../scripts/acacia-build.py) defines these profiles. `normal`
sets `acacia_compiler_profile=release`, adding `-Ofast -march=native`; its
binaries may not run on another CPU.

For `self-benchmark.sh`, select `normal` (default), `checked` or `lowmem` with
`BENCHMARK_COMPILE_PROFILE`; `-L` also selects `lowmem`. Debug builds use the
README's Meson command. `BENCHMARK_COMPILE_JOBS` and `BENCHMARK_TEST_JOBS`
control parallelism and both default to 1.

`acacia_simd_width` is a compile-time choice: `native` (default), `compatible`
(128 bits), or `max` (largest fixed size). It does not dispatch at runtime.

## Translation effort

`--translation-effort` accepts `high`, `medium`, and `low`, with optional
overrides for named arms. This example lowers one worker's effort:

```bash
build_dir=${ACACIA_BUILD_DIR:-build}
"$build_dir/src/acacia-bonsai" -f 'G F req -> G F grant' -i req -o grant \
  --arms real:small:backward,unreal:formula:forward \
  --translation-effort high,unreal:formula:forward=low
```

The Meson option `acacia_default_translation_effort` uses the same syntax for a
build default. A runtime value replaces that default entirely; arms without an
override then use `high` unless a bare level sets another default.

Overrides apply to selected arms using the `frozen-graph` provider and to
`closure-recurrence` arms in `--candidate-mode fallback`, where effort controls
the fallback translation. A runtime override for an inactive arm or unsupported
provider is an error. Build-default overrides without an active translating arm
are ignored. Add `:provider` to an arm name if it would otherwise match more
than one selected worker.

The `closure-recurrence` construction uses the existing equal worker memory
share: half the smaller of the scope/address-space limit and 8 GiB, divided by
the selected worker count. `ACACIA_SPOT_MAX_PROVIDER_BYTES` overrides this
budget in bytes (zero forces failure). Both retained storage estimates and
sampled worker RSS enforce it, including BDD storage and allocator overhead.

## Parity arms

`both:parity:spot` translates the original positive specification with Spot's
high-level deterministic generic-acceptance translation through
`src/solver/parity/route.{hh,cc}`. It preserves declared I/O, including unused
signals. Raw LTL is Mealy; TLSF applies effective-Mealy lowering once and ordinary
controller conversion for Moore targets. Translation skips realizability
simplification, decomposition, I/O swapping and extra timing shifts.

`both:parity:oxidd` uses tlsf-tools to build a deterministic parity automaton
(DPA) from native TLSF. The C implementation first admits Boolean combinations
of syntactic safety formulas, co-safety formulas, `G(q)` and `F(r)`. For
finite-window formulas `b`, the body `q` combines `b` and `F(b)` by
conjunction and disjunction. The body `r` does the same with `b` and `G(b)`.
Only an unsupported result during DPA creation triggers a retry with the
general Boolean Π2/Σ2 grammar. Both attempts share the same deadline.

Lean proves the reference construction. Offline checks compare the general C
construction with that reference on a recorded sample. For other formulas,
the implementation relies on tests and the sample results. The completed DPA
feeds an exact parity game and supports synthesis.

Production trusts completed parity results and controllers; independent
checks run in tests.

The process supervisor handles cancellation and invocation deadlines.
`both:parity:spot` relies on the supervisor to limit the time spent solving.
`both:parity:oxidd` sets its deadline to 120 seconds from the start of
construction or the invocation deadline, whichever comes first. The worker
checks it during import and between later solving and controller-encoding stages.

Parity workers use the obligation helper's address-space cap. By default, the
soft RSS share is half the available cap divided by the number of scheduled
workers. The supervisor counts a slot for the obligation helper once it allocates
the helper's shared control, even if the helper never runs. With a finite
cgroup limit and `--parity-memory-share headroom`, OxiDD excludes
`both:symcount:spot` when sizing its construction budget. The supervisor
counts that arm for the runtime RSS share.

With `--budget-slots`, these divisors come from the default decision race for
the input mode. Scoped headroom also excludes the default count slot from OxiDD
construction when count is omitted. See the [CLI matching conditions](cli.md#choose-solver-workers).

On Linux, the supervisor enforces the default `headroom` share when
`memory.current` is at or above seven-eighths of a finite `memory.max`. It
enforces the `equal` share if either reading is unavailable or the limit
is unbounded. A resource stop or a decline supplies no verdict. If all
workers stop or decline without deciding, the invocation reports UNKNOWN.
Missing phase records stay unknown.
