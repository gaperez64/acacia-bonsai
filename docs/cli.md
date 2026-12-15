# Command line

[Build the CLI](../README.md#build), then run from the repository root in Bash:

```bash
build_dir=${ACACIA_BUILD_DIR:-build}
"$build_dir/src/acacia-bonsai" --help
"$build_dir/src/acacia-bonsai" --version
```

`--help` exits 0; `--version` prints version/configuration and exits 2.

## Read a specification

`-f` takes a quoted formula; `-i` and `-o` take comma-separated input/output
names. Declare every proposition; use an empty string for an empty list:

```bash
"$build_dir/src/acacia-bonsai" -f 'G (req -> F grant)' -i req -o grant
"$build_dir/src/acacia-bonsai" -f 'G grant' -i '' -o grant
```

`-F` reads a formula file and still requires `-i`/`-o`:

```bash
"$build_dir/src/acacia-bonsai" -F tests/ltl/realizable/ltl2dba_U1_1.ltl -i p_0 -o acc
```

`-T`/`--tlsf` reads TLSF, including I/O declarations and timing, without an
external converter:

```bash
"$build_dir/src/acacia-bonsai" -T examples/realizable.tlsf
"$build_dir/src/acacia-bonsai" -T examples/unrealizable-small.tlsf
```

The first TLSF example is realizable, the second unrealizable (exit 1).
Raw LTL uses Mealy timing: the controller sees current inputs before choosing
outputs. TLSF can specify Moore timing, where it chooses first.

## Read the result

| Verdict | Exit | Meaning |
|---|---:|---|
| `REALIZABLE` | 0 | A controller can satisfy the specification. |
| `UNREALIZABLE` | 1 | No controller can satisfy it. |
| `UNKNOWN` | 2 | The run ended without a final verdict. With `-s`, a controller write failure can also produce this status. |
| Error | 3 | Invalid input/options or execution failure; read stderr. |

Status 1 is a valid answer and stops shells using `set -e`. Worker diagnostics
also go to stderr.

## Write a controller

`-s FILE` writes ASCII AIGER after a REALIZABLE result, respecting the TLSF target,
including Moore. See the [quick start](../README.md#quick-start).
The [Docker wrapper](../Docker/README.md#write-a-controller) can write to stdout.

Portfolio workers stage controllers in a private directory named
`.acacia-private-XXXXXX` in `FILE`'s parent, independent of its basename length.
Staging leaves the requested `FILE` untouched until publication begins.
After cancelling and reaping competitors, the parent forks a publisher to copy
the selected controller to its destination. The initial write follows symlinks
and truncates an existing file in place, preserving its inode, ownership,
ordinary permission bits and hard links. New files use the caller's umask.
If ABC produces a smaller controller and the target is a singly linked regular
file, it can replace the target atomically, copying its ordinary permission bits.

The parent supervises publication under the invocation deadline and cancellation
signals. REALIZABLE requires a successful publisher exit and a final acceptance
check. If the write fails or a signal kills the publisher, the parent reports
UNKNOWN with no winner. It removes the staging directory on normal exit,
handled interruption or timeout. Killing it with `SIGKILL` can leave the
directory and partial private files behind. You can remove them after the
invocation stops.

If private staging is unavailable, the parent selects the first worker to
prove a verdict. A selected worker that proves realizability writes directly
to the requested file, overwriting an existing writable file. If a parity
worker's write fails, that worker returns UNKNOWN. The parent resumes the
competitors, and another worker can still win. With phase recording enabled,
the failed worker's records include `controller_export_failed`.

Extraction turns and their memory checks require Linux, as does optional parity
reduction (#467). On other platforms, the parent selects the first worker to
prove a verdict and resumes the others if extraction fails.

On Linux with concurrent extraction enabled, the first selected extractor
keeps running under its original resource policy. After its grace period, at
most one fallback can run alongside it. The parent accepts the first eligible
worker it observes exiting with the latched verdict. For `REALIZABLE`, that
worker must also have closed its controller file. The parent cancels and reaps
the other workers before publishing the file.

The grace period and each fallback's first turn use one quarter of the time
remaining before `ACACIA_OUTER_DEADLINE_MONOTONIC` (absolute monotonic seconds),
or 2 s without a known deadline. Fallbacks rotate, and each fallback's later
turns double in length, up to the time remaining at the start of the turn.
The grace period is based on [recorded SYNTCOMP26 extraction timings](../benchmarking/legacy-phase-records.md?plain=1#L62-L65).

When the grace period or a fallback's turn ends, workers with a ready proof
matching the first verdict have priority. If none qualifies, an undecided
worker capable of that verdict can take a turn to finish its proof. It can
export only after proving the matching verdict. The parent rejects an opposite
verdict. Workers capable only of the opposite verdict stay stopped. Each
priority class keeps its own round-robin cursor across turns in the other class.

Admission reserves the sum of latent anonymous capacity `max(0, VmData - RssAnon)`,
COW exposure (conservatively its
admission RSS), and growth allowance `max(64 MiB, admission RSS)` below the scope's
last eighth. Admission also reserves the original's nonnegative RSS increase since
the current grace or turn began. During concurrent extraction, every 10 ms poll
reads `memory.current` for every previously admitted fallback, including stopped
ones; headroom at or below the last eighth plus its latent/COW/growth reservation
immediately kills one fallback, with nonblocking reaping. After its leader and
tracked descendants are reaped, headroom is checked again; reclamation continues
one victim at a time until the remaining reservations fit or no fallback remains.
The original is never a reclamation victim. Rotation keeps stopped fallbacks
available for later turns while headroom permits. Another fallback needs headroom
above the last eighth plus its own reservation and the original's sampled growth.
The last eighth cushions growth
between polls; crossing it would require the original to allocate more than
`memory.max/8` in one poll, implausible for these extractors. The fallback's own
growth stays capped by `RLIMIT_AS`.

Without a readable finite scope limit (`memory.max=max` included), a concurrent
fallback's own parity or obligation-helper RSS share must exceed its reservation
plus the original extractor's sampled growth. An ordinary worker has no such
share and can bypass admission once it is the sole survivor. If no fallback
qualifies after the grace period, the original extractor continues alone.

Phase records report `scope_headroom` if a required memory sample is missing
or the available headroom or RSS share is too small. If the parent cannot set
the fallback's address-space cap, it records `address_space_limit_failed`.

On Linux with private staging, the parent disables concurrent extraction if it
finds neither a readable finite scope limit nor a nonzero parity or helper RSS
share. It selects the first worker to prove a verdict and resumes the others if
extraction fails. With phase recording enabled, this selection produces
`parent_extraction:no_budget`.

The fallback's soft address-space limit is capped at its current mapping size
plus **only the growth allowance**; RSS supervision additionally enforces
admission RSS plus growth. The same admission checks and limits apply to undecided
workers. Allocation failure discards that worker. A sole surviving fallback regains
its pre-admission soft address-space limit and loses the additional RSS ceiling. ASan skips both the
address-space cap and latent term with a diagnostic because its shadow mappings
inflate `VmData`; COW/growth admission and RSS supervision remain active.
Discarded workers and their tracked descendants are killed and polled without
blocking supervision; admission waits until their reclamation completes.
If the original fails, unusable workers are reclaimed one at a time and admission
retried before matching unfinished searches are reclaimed.
Decision-only runs skip this scheduling and its cgroup-memory probes.

`--parity-mealy-reduction none|bisim|bisim-output|reselect` selects the parity route's
post-extraction reduction under `-s` only. `bisim-output` uses Spot's
bisimulation with output assignment (simplification level 2); `bisim` uses level 1.
Both preserve realization by specializing the selected controller's allowed output
traces. `none` restores the previous extraction and encoding pipeline. Decision
runs do not execute any reduction. Machines above 512 states, 8,192 edges, or
65,536 label BDD nodes (summed over edges) skip the optional work. SAT minimization
is deliberately excluded because Spot's API offers no cancellation budget.
The default, `reselect`, additionally re-solves a copy of small tier-4 arenas after sorting
outgoing edges by destination, then applies level 2. It retains the alternative
only if its encoded circuit has fewer AND gates plus latches. The second solve is
skipped above 2,048 arena states, 8,192 arena edges, or four acceptance sets. It does not change
the decision solve, winning regions, or exported game certificates.

The incumbent is encoded before optional work starts. Both attempts share at most
200 ms and 5% of the time remaining before the invocation deadline. Each runs in a
forked child with a private address-space/RSS cap of at most 512 MiB; the restriction
prepass uses the same subprocess supervisor. With a finite `memory.max`, scope usage must
leave room below the portfolio's 7/8 kill threshold for the child plus a full
resident copy-on-write margin (at least 64 MiB) and result transfer. The child cap
uses at most half the headroom left after that margin. With `memory.max=max`, an
absent memory controller/file, or no cgroup support, there is no finite threshold:
reduction runs within its own time and memory caps without reading `memory.current`.
In either case the child cap also reserves the worker's resident set and result
mapping within the supervisor's per-worker RSS share. Skip if the remaining cap
cannot cover the child's inherited RSS plus 64 MiB, or if worker RSS cannot be read.
Reduction requires RSS sampling, which is supported only on Linux today. On other
platforms it skips reduction and exports the unreduced incumbent controller.
Insufficient finite headroom records `scope_headroom`; an exhausted worker share
records `rss_share`. A present but unreadable, empty, malformed or overflowing
`memory.max`, unreadable cgroup membership, or missing/unreadable/malformed
`memory.current` under a finite limit records `scope_memory` and skips reduction.
A timeout, resource limit, child failure, invalid result, or non-improvement retains the
incumbent. Accepted AIGER is capped
at 1 MiB and checked structurally without rebuilding BDDs in the parent. The
200 ms cap also applies when no invocation deadline is supplied.
`parity_reduction_attempt` phase records report the option, attempt, outcome,
cause, wall time, deadline, and memory cap.

`--aiger-abc on|off` shrinks the encoded controller under `-s` (default `on` with
ABC, `off` otherwise). Its separate budget is the smaller of 5 s and 25% of the
remaining invocation time, or 5 s without a deadline; an expired deadline skips
ABC. Staging and payloads are limited to 1/16 of the child's memory cap, at most
32 MiB. It uses the same memory supervision and retains the incumbent on every
failure or non-improvement. The Mealy reduction limits above are unchanged.
With private staging, ABC runs from the supervised publisher after competitors
are reaped and Spot's controller is closed at the requested destination. Its
child-only helper can replace that file atomically only after interface validation
and a strict size improvement. Symlinks keep pointing to their targets; FIFOs and
multiply linked files retain Spot's output. Without private staging, the selected
worker performs the same optional pass after closing Spot's output.

`--aiger-mode MODE` selects Spot's runtime encoder for every synthesis route.
The default encoder remains `isop`. Use `ite` (if-then-else),
`isop` (irredundant sum of products), or `both` (try both and keep the smaller encoding).
Append `+dc` to use output don't-cares, `+ud` to try negated conditions too, and
`+sub0`, `+sub1`, or `+sub2` for no splitting, input/latch/gate splitting (ISOP),
or common-subexpression search. Modifiers may appear in any order; repeated
modifiers follow Spot's behavior (the last `subN` wins). For example:

```bash
"$build_dir/src/acacia-bonsai" -T examples/realizable.tlsf -s controller.aag \
  --aiger-mode both+ud
```

Spot 2.16 also accepts `optim` (experimental global BDD encoding) and a
comma-separated list of alternatives, retaining the circuit with the fewest
gates. Acacia accepts a canonical subset of Spot's syntax: no empty components.
Empty methods/modifiers (including trailing `+` or `,`) and unknown tokens are
rejected before solving, both by the CLI parser and direct C++ entry points.
The flag is case-sensitive; the dual modifier is spelled `+ud`, not `+dual`.
This option changes encoding only; strategy extraction and the selected reduction
are independent. Compare sizes only after independent verification.
Component output metadata is restricted to each machine's atomic propositions
and checked against the explicit output partition before encoding. This fixes
the overlapping output declarations that caused incorrect `+dc` controllers
in decomposed synthesis (#466). Unused interface outputs are retained in the
explicit partition so the encoder still emits their default values.

## Choose solver workers

The portfolio runs workers called arms. `--arms` replaces the configured
default list. With `-s`, the parser keeps only the first ordinary realizability
arm if several are selected. It adds ordinary fallbacks as needed for the Spot
obligation worker.

```bash
"$build_dir/src/acacia-bonsai" -f 'G F req -> G F grant' -i req -o grant \
  --arms real:small:backward,unreal:formula:forward
```

`real:small:backward` proves realizability with small-automaton translation and
backward search. `unreal:formula:forward` proves unrealizability through a formula
transformation and forward search. Compiled components determine available arms;
see [configuration](configuration.md) and `--help`.

`ACACIA_SYMCOUNT_MODE=named` is an experimental measurement switch for
`--arms both:symcount:spot`. It keeps each client's monitor state and move
in index order. Admission, monitors and the Spot parity solver are shared
with the count quotient. To measure that quotient, use
`ACACIA_SYMCOUNT_MODE=count`. With `ACACIA_PHASE_RECORDS` set, both settings
emit `symcount_vertices` and `symcount_edges` stage metrics when the arena
has been built. Their worker and stage IDs identify the attempt. The same
stage records the direct or encoded route, family size, and guard pass.
These metrics measure the reachable arena with intermediate turns, output
pruning, coalesced duplicate successors, and sink collapse where applicable.
Unset `ACACIA_SYMCOUNT_MODE` for the default count arm.

`benchmarking/cav/count-vs-named.py` runs a frozen binary once per size and
mode in an 8 GiB scope with swap disabled. It uses the TLSF tools command
`tlsf2tlsf --param` to override the family parameter and writes TSV to standard
output. Set `TLSF2TLSF` to the executable if it is outside `PATH`.
Paired sizes and timings require the same decisive verdict on checked,
directly indexed attempts with the same family size and guard pass. The wall
and worker CPU intervals start at classification for that attempt and end
when the shared Spot solve returns. The strategy check and any encoded replay
still run before the verdict.

```bash
python3 benchmarking/cav/count-vs-named.py --binary "$build_dir/src/acacia-bonsai" \
  --cap 10 --parameter n tests/fixtures/symcount/indexed-recurrence.tlsf 2 3
```

`--budget-slots N` uses the default decision race's divisors for main
construction limits and process RSS shares. Select a subset of the default
workers and set `N` to the full default count for the input mode, including any
optional obligation helper. Use `--budget-slots 7` for a TLSF decision with the first
`docker_default` preset. TLSF inputs must pass the default race's legacy
preparation, even when the selection omits the legacy arms. Combining the
pin with `-s` is an error. For a pinned run, only selected arms can start or
supply a verdict. Acacia resolves `--translation-effort` against the effective
default worker list and uses those settings for the retained legacy arms.

Parity, count, and the obligation helper's `equal` policy use `N` for their
RSS shares. Ordinary construction excludes the default helper slot. Under
scoped headroom accounting, OxiDD parity construction also excludes the default
count slot, even if count is omitted. The count worker's graph limit uses the
full memory cap.

Use the same memory scope, share policies and solver time budget for both
runs. Set `ACACIA_OUTER_DEADLINE_MONOTONIC` to the absolute deadline in
monotonic seconds immediately before launching Acacia inside the scope.
The budget covers frontend preparation and solving. Matching requires the
reference workers and helper control to set up successfully. Use setup
diagnostics and worker records to exclude affected pairs.

Preprocessing order follows the selected workers, including which legacy arm
publishes eligibility for the helper. With the restriction prepass enabled,
Acacia rejects a pinned TLSF selection before launch with exit status 3 if it
would move a polarity's restriction prepass to another arm. Removing every
eligible arm of a polarity drops its prepass. CPU contention, helper admission
and live headroom can vary with the selection.

Help and usage errors include three lines for `--budget-slots` and describe
how it affects `--obligation-memory-share equal`. GNU `getopt_long` accepts
unambiguous prefixes such as `--b`.

`-r LIST` selects realizability with `small`/`any` translation; `-u LIST` selects
unrealizability via `formula`, `automaton` or `both`. Each enables only its own
direction unless both are supplied. Both need values and cannot combine with
`--arms`.

For workers that use counter bounds, `-M` sets the starting bound (default 2),
`-I` the increment (3) and `-K` the stopping threshold (99). Supplying `-K`
alone tests a single bound. The ordinary schedule clamps its last step to
`-K`. An equivariant schedule takes the full increment and can step past
`-K`. Exhausting the schedule without a proof can return UNKNOWN.
