#!/usr/bin/env python3
"""Check literal slash-delimited AP names in Spot-backed solver paths."""

import subprocess
import sys


binary = sys.argv[1]
legacy = "real:small:backward,unreal:formula:backward"
failures = []
for formula, inputs, outputs, arms in [
    ('G "/^i$/"', '/^i$/', 'i', legacy),
    ('G ((i & j) | (!i & !j))', 'i,j', '/^i$/', legacy),
    ('G ("/i/" <-> X i)', 'i', '/i/', 'both:obligation:spot'),
]:
    result = subprocess.run([binary, "-f", formula, "-i", inputs, "-o", outputs, "--arms", arms],
                            capture_output=True, text=True, timeout=60)
    if (result.returncode, result.stdout, result.stderr) != (1, "UNREALIZABLE\n", ""):
        failures.append(f"{formula} with {arms} expected UNREALIZABLE, got {result!r}")
if failures:
    raise SystemExit("\n".join(failures))
