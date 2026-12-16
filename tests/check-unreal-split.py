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

failures = []


def check_verdict(arm, source, expected, options=()):
    command = [binary, "--arms", arm, *options, *source]
    try:
        result = subprocess.run(command, capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired) as error:
        failures.append(f"{command!r}: {error}")
        return

    expected_stdout = {0: "REALIZABLE\n", 1: "UNREALIZABLE\n", 2: ""}
    if (result.returncode not in expected
            or result.stdout != expected_stdout.get(result.returncode)
            or '"stage":"child_signal"' in result.stderr):
        failures.append(f"{command!r}: expected exit code in {expected}, got {result!r}")


for case in range(1, 10):
    matches = sorted(fixtures.glob(f"m{case}-*.tlsf"))
    if len(matches) != 1:
        failures.append(f"m{case}: expected one TLSF fixture, found {matches!r}")
        continue
    expected = 1 if case == 9 else 2
    check_verdict(unreal_arm, ["-T", str(matches[0])], (expected,), unreal_options)

# First ltlsynt.test regression for Spot #665, item 1.
source = ["-f", "(G(i -> o1) & G(o2 <-> j)) -> (G(i & o1) & F o2)",
          "-i", "i,j", "-o", "o1,o2"]
check_verdict(unreal_arm, source, (2,), unreal_options)

# The environment can satisfy i & j initially and falsify o <-> X i.
source = ["-f", "(i & j) -> ((o <-> X i) & (p <-> j))", "-i", "i,j", "-o", "o,p"]
check_verdict(unreal_arm, source, (1,), unreal_options)

# Replay the P4 findings with the implicated arm and Spot parity.
for seed in ("190bf2", "1c75aa", "bbaf42"):
    source = ["-T", str(fixtures / f"seed-{seed}.tlsf")]
    check_verdict(unreal_arm, source, (0, 2))
    check_verdict("both:parity:spot", source, (0,))

if failures:
    sys.exit("\n".join(failures))
