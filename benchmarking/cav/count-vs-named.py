#!/usr/bin/env python3
"""Measure the two symcount arenas on instances of one TLSF family."""

import argparse
import csv
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchlib import classify_acacia_run, load_phase_records, run_systemd_scope  # noqa: E402


ADMISSION = ("route", "family_size", "guarded")
MEASUREMENTS = ("vertices", "edges", "build_solve_wall_ns", "build_solve_cpu_ns")


def completed_attempt(records):
    attempts = []
    for process in records.processes:
        for event in process.events:
            if event.get("event") != "stage_completion" or event.get("stage") != "symcount_attempt":
                continue
            stage = event["stage_id"]
            metrics = {e["key"].removeprefix("symcount_"): e["value"] for e in process.events
                       if e.get("event") == "stage_metric" and e["stage_id"] == stage}
            if all(key in metrics for key in (*ADMISSION, *MEASUREMENTS)):
                attempts.append(dict(metrics, attempt=stage))
    return attempts[0] if len(attempts) == 1 else {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--binary", type=Path, required=True, help="frozen acacia-bonsai executable")
    parser.add_argument("--parameter", default="n", help="TLSF size parameter (default: n)")
    parser.add_argument("--cap", type=float, required=True, help="wall time cap per solve in seconds")
    parser.add_argument("family", type=Path)
    parser.add_argument("sizes", type=int, nargs="+")
    args = parser.parse_args()
    binary = args.binary.resolve(strict=True)
    tlsf2tlsf = os.environ.get("TLSF2TLSF", "tlsf2tlsf")
    writer = csv.writer(sys.stdout, delimiter="\t", lineterminator="\n")
    writer.writerow(("size", "mode", "verdict", "attempt", *ADMISSION,
                     "build_solve_wall_s", "build_solve_cpu_s", "vertices", "edges", "exit_status"))
    with TemporaryDirectory(prefix="acacia-count-vs-named-") as temp:
        scratch = Path(temp)
        for size in args.sizes:
            spec = scratch / f"{size}.tlsf"
            with spec.open("wb") as out:
                subprocess.run([tlsf2tlsf, "--param", f"{args.parameter}={size}",
                                args.family.resolve()], stdout=out, check=True, timeout=60)
            rows = []
            for mode in ("count", "named"):
                with TemporaryDirectory(dir=scratch) as phases:
                    run = run_systemd_scope(
                        [str(binary), "--arms", "both:symcount:spot", "-T", str(spec)],
                        args.cap, "8G", "0", unit_prefix="acacia-count-vs-named",
                        env=dict(os.environ, ACACIA_SYMCOUNT_MODE=mode, ACACIA_PHASE_RECORDS=phases),
                        scratch_root=scratch,
                    )
                    verdict = classify_acacia_run(run)
                    attempt = (completed_attempt(load_phase_records(phases))
                               if verdict in ("REALIZABLE", "UNREALIZABLE") else {})
                rows.append((mode, verdict, attempt, run.returncode))
                if verdict == "ERROR" and run.stderr:
                    print(run.stderr, file=sys.stderr, end="")
            _, count_verdict, count, _ = rows[0]
            _, named_verdict, named, _ = rows[1]
            paired = (count_verdict == named_verdict and count.get("route") == "direct"
                      and all(count.get(key) == named.get(key) for key in ADMISSION))
            for mode, verdict, attempt, status in rows:
                measurements = (None,) * len(MEASUREMENTS)
                if paired:
                    measurements = (int(attempt["build_solve_wall_ns"]) / 1e9,
                                    int(attempt["build_solve_cpu_ns"]) / 1e9,
                                    attempt["vertices"], attempt["edges"])
                writer.writerow((size, mode, verdict, attempt.get("attempt"),
                                 *(attempt.get(key) for key in ADMISSION), *measurements, status))
            sys.stdout.flush()


if __name__ == "__main__":
    main()
