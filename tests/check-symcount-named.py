"""Check both count-arm modes and optionally compare the default to master."""

import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory


def run(binary, fixture, mode=None):
    with TemporaryDirectory() as phases:
        env = dict(os.environ, ACACIA_PHASE_RECORDS=phases)
        env.pop("ACACIA_SYMCOUNT_MODE", None)
        if mode is not None:
            env["ACACIA_SYMCOUNT_MODE"] = mode
        done = subprocess.run([binary, "--arms", "both:symcount:spot", "-T", fixture],
                              capture_output=True, timeout=15, env=env)
        records = [[json.loads(line) for line in path.read_bytes().splitlines()]
                   for path in Path(phases).glob("*.jsonl")]
    return (done.returncode, done.stdout, done.stderr), records


def stable_records(records):
    volatile = {"pid", "worker_pid", "start_ticks", "rss_kb", "peak_rss_kb", "mallinfo2"}
    return sorted(
        json.dumps([{k: None if k in volatile or k.endswith("_ns") else v
                     for k, v in r.items()} for r in process], separators=(",", ":"))
        for process in records
    )


def completed_arena(records):
    (process, attempt), = [
        (process, r["stage_id"]) for process in records for r in process
        if r.get("event") == "stage_completion" and r.get("stage") == "symcount_attempt"
    ]
    return {r["key"]: r["value"] for r in process
            if r.get("event") == "stage_metric" and r["stage_id"] == attempt}


binary = Path(sys.argv[1]).resolve()
fixtures = Path(__file__).resolve().parent / "fixtures" / "symcount"
cases = [
    # Copy has d=2. Of the 2**2 tuples, only good/good avoids the shared
    # rejecting sink. Good/good has two incoming colours and 2**2 named
    # input moves (three quotient moves). Each system vertex has two targets.
    ("indexed-copy.tlsf", 0, "direct", 2, (6, 13), (7, 17)),
    # Of the 2**2 breakpoint tuples, 11 resets to 00. The 00 tuple has
    # four incoming colours including the initial colour. Each singleton
    # tuple has one colour. The 12 system vertices offer one output each.
    ("breakpoint.tlsf", 1, "direct", 2, (12, 23), (18, 36)),
    # Physical admission declines here, so compare the certified encoded route too.
    ("both-count-routes.tlsf", 0, "encoded", 2, (45, 70), (87, 174)),
]


def check_case(fixture, status, route, family_size, count_size, named_size):
    verdict = (status, b"UNREALIZABLE\n" if status else b"REALIZABLE\n", b"")
    default, records = run(binary, fixture)
    assert default == verdict, (fixture, default)
    assert not any(r.get("key", "").startswith("symcount_") for p in records for r in p), records
    if len(sys.argv) > 2:
        baseline, baseline_records = run(Path(sys.argv[2]).resolve(), fixture)
        assert default == baseline, (fixture, default, baseline)
        before, after = stable_records(baseline_records), stable_records(records)
        assert before == after, (fixture, before, after)
    for mode, expected in (("count", count_size), ("named", named_size)):
        output, records = run(binary, fixture, mode)
        assert output == verdict, (fixture, mode, output)
        arena = completed_arena(records)
        assert arena["symcount_route"] == route, arena
        assert int(arena["symcount_family_size"]) == family_size, arena
        assert arena["symcount_guarded"] == "0", arena
        measured = int(arena["symcount_vertices"]), int(arena["symcount_edges"])
        assert measured == expected, (fixture, mode, arena)
        if route == "direct":
            for key in ("symcount_build_solve_wall_ns", "symcount_build_solve_cpu_ns"):
                assert int(arena[key]) > 0, (fixture, mode, arena)


for name, *case in cases:
    check_case(fixtures / name, *case)

with TemporaryDirectory() as directory:
    base = (fixtures.parent / "encoded-fold.tlsf").read_text()
    request_stable = "&&[0 <= i < nbits(n)] (request[i] <-> X request[i])"
    losing = Path(directory) / "encoded-fold-losing.tlsf"
    losing.write_text(base.replace("n = 5;", "n = 3;").replace(
        "GUARANTEE {", f"GUARANTEE {{ X ({request_stable});"
    ))
    check_case(losing, 1, "encoded", 3, (632, 2216), (3140, 12560))
