#!/usr/bin/env python3
"""Check the Spot #672 reproducer in isolation and in the default race."""

import subprocess
import sys


binary, fixture, default_arms = sys.argv[1:]
parity = "both:parity:spot"
obligation = "both:obligation:spot"
unreal = (1, "UNREALIZABLE\n")
unknown = (2, "")
cases = [
    (parity, unreal),
    (obligation, unknown),  # The fixture is outside the obligation fragment.
    ("both:symcount:spot", unknown),  # It has no indexed family.
    (f"{parity},{obligation}", unreal),
]
if parity in {arm.strip() for arm in default_arms.split(",")}:
    cases.append(("", unreal))

for arm, expected in cases:
    flags = ["--arms", arm] if arm else []
    result = subprocess.run([binary, "-T", fixture, *flags], capture_output=True,
                            text=True, timeout=60)
    if (result.returncode, result.stdout) != expected or (
        expected == unknown and result.stderr != "UNKNOWN\n"
    ):
        raise SystemExit(f"{arm or 'default race'} expected {expected!r}, got {result!r}")
