"""A symcount width decline must still let the obligation arm decide."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile

from obligation_test_support import records

with tempfile.TemporaryDirectory() as directory:
    spec = Path(directory) / "unused-wide-bus.tlsf"
    # UINT16_MAX + 1 is the smallest family that symcount declines by width.
    spec.write_text('''INFO { TITLE: "unused bus" SEMANTICS: Mealy TARGET: Mealy }
MAIN { INPUTS { p[65536]; } OUTPUTS { y; } GUARANTEE { &&[0 <= i < 2] true; } }''')
    run = subprocess.run(
        [sys.argv[1], "--arms", "both:symcount:spot,both:obligation:spot", "-T", spec],
        env=dict(os.environ, ACACIA_PHASE_RECORDS=directory), capture_output=True, text=True,
    )
    rows = records(Path(directory))
assert run.returncode == 0 and run.stdout.strip() == "REALIZABLE", run
assert any(r.get("decline_detail") == "index count exceeds uint16_t" for r in rows), rows
assert any(r.get("phase") == "record_summary" and r["arm"] == "both:symcount:spot"
           for r in rows), rows
assert [r["effective_backend"] for r in rows if r.get("event") == "parent_winner"] == [
    "obligation"], rows
