#!/usr/bin/env python3
"""Replay assumption-dropping decomposition regressions."""

from pathlib import Path
import subprocess
import sys


binary, fixture_dir, guarded = sys.argv[1:]
fixtures = Path(fixture_dir)
unreal_arm = "unreal:formula:backward"
unreal_options = ["--weakening", "off", "--restriction-prepass", "off"]
if guarded == "true":
    unreal_arm = "unreal:formula:spot-guarded-sparse:closure-recurrence"
    unreal_options += ["--candidate-mode", "fallback"]


def verdict(arm, source, options=()):
    command = [binary, "--arms", arm, *options, *source]
    result = subprocess.run(command, capture_output=True, text=True, timeout=5)
    expected_stdout = {0: "REALIZABLE\n", 1: "UNREALIZABLE\n", 2: ""}
    assert result.stdout == expected_stdout.get(result.returncode), (command, result)
    return result.returncode


for case in range(1, 10):
    source, = fixtures.glob(f"m{case}-*.tlsf")
    expected = 1 if case == 9 else 2
    assert verdict(unreal_arm, ["-T", str(source)], unreal_options) == expected, source

# These are Spot's two ltlsynt.test regressions for issue #665, item 1.
for formula, inputs, outputs in (
    ("(G(i -> o1) & G(o2 <-> j)) -> (G(i & o1) & F o2)", "i,j", "o1,o2"),
    ("(GF(p & (x->q)) & GF!(p & (x->q))) -> (X false & G(q->p))", "x", "p,q"),
):
    source = ["-f", formula, "-i", inputs, "-o", outputs]
    assert verdict(unreal_arm, source, unreal_options) == 2, formula

# The environment can satisfy i & j initially and falsify o <-> X i.
source = ["-f", "(i & j) -> ((o <-> X i) & (p <-> j))", "-i", "i,j", "-o", "o,p"]
assert verdict(unreal_arm, source, unreal_options) == 1, source

# Run the formula arm and the peers that gave definitive answers in the P4 findings.
parity = "both:parity:spot"
arms = (unreal_arm, "real:small:backward:frozen-graph", "both:obligation:spot",
        parity, "both:parity:oxidd")
for seed in ("190bf2", "1c75aa", "bbaf42"):
    source = ["-T", str(fixtures / f"seed-{seed}.tlsf")]
    answers = {arm: verdict(arm, source) for arm in arms}
    assert answers[parity] == 0 and 1 not in answers.values(), (source, answers)
