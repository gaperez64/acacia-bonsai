"""Attribute each observed decision and join the ablation-loss reruns."""

from collections import Counter, defaultdict
import json
import subprocess
import sys

from archive import (FINAL2, OUT, ROOT, SOLVED, CAPS, load_tool, parent_winner, phase_records, read, relative,
                     source_hashes, winner_identity, winner_route, worker_identity, worker_phase_drops, write)

OUT = OUT / "rq2"
ABLATIONS = ("minus-native", "minus-parity-oxidd", "minus-gr1-lift", "minus-spot", "minus-symcount")
PHASE_TABLE = "benchmarking/legacy-phase-table.py"
TIMING_FIELDS = ("phase", "stage", "phase_id", "parent_phase_id", "subjob", "run_id",
                 "entry_ns", "mono_ns", "wall_ns", "cpu_ns", "elapsed_ns", "outcome", "reason",
                 "candidate", "cause")


def compact(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True)


def details(records, events, arm_for):
    declines = defaultdict(set)
    bounds = defaultdict(set)
    for pid, history in events.items():
        arm = arm_for.get(pid)
        if not arm:
            continue
        for e in history:
            k = e.get("value") if e.get("key") == "k" else e.get("k")
            if type(k) is int and k >= 0:
                bounds[arm].add(k)
            if e.get("event") in ("decline", "route_stopped") and e.get("reason") not in ("", "none", None):
                declines[arm].add(f"{e['route']}/{e['stage']}: {e['reason']}")
            if e.get("event") == "terminal_result" and e.get("exit_code", 0) > 1:
                if e.get("reason") not in ("", "none", None):
                    declines[arm].add(f"{e['route']}/{e['stage']}: {e['reason']}")
            if e.get("event") == "obligation_completion" and e["reason"] != "completed":
                declines[arm].add(f"obligation_completion: {e['reason']}")
    for p in records.processes:
        for e in p.reassembled_events():
            arm = arm_for.get(str(e.get("worker_pid")))
            if e.get("event") == "decline_detail" and arm:
                detail = e["decline_detail"]
                declines[arm].add(detail if e["complete"] else f"{detail} [partial]")
    return [compact({k: sorted(v) for k, v in data.items()}) for data in (declines, bounds)]


def phase_occurrences(records, arm_for, build_rows):
    phases = []
    stage_censors = {}
    obligation_completions = set()
    for process in records.processes:
        emitter = process.name.split(".", 1)[0].removesuffix("-final")
        for event in process.events:
            kind = event.get("event", "phase")
            if kind == "stage_censored":
                key = str(event["worker_pid"]), event["stage_id"]
                stage_censors[key] = {k: event[k] for k in ("entry_ns", "mono_ns", "signal")}
            timed_decline = event.get("phase") == "budget_decline" and "elapsed_ns" in event
            if kind.startswith("stage_") or not (timed_decline or {"wall_ns", "cpu_ns"} & event.keys()):
                continue
            pid = str(event.get("worker_pid", emitter))
            state = "observed"
            timing = {k: event[k] for k in TIMING_FIELDS if event.get(k) is not None}
            if timed_decline:
                state = "stopped"
            elif kind in ("accounting_end", "accounting_segment"):
                state = "completed"
            elif kind in ("accounting_censored", "accounting_segment_censored"):
                state = "censored"
                if event["mono_ns"] >= event["entry_ns"]:
                    timing["censored_lower_ns"] = event["mono_ns"] - event["entry_ns"]
            elif kind == "obligation_completion":
                obligation_completions.add(pid)
                outcome = event["outcome"]
                state = ("censored" if outcome == "cancelled" else
                         "completed" if outcome.startswith("completed_") else "stopped")
            phases.append(dict(timing, record_type=kind, state=state, worker_pid=pid if pid in arm_for else "",
                               arm=arm_for.get(pid, event.get("arm", "")), emitter=process.name))
    for row in build_rows("", records):
        source = row.get("entry_source")
        if source == "native-summary":
            continue  # The observed record is already in phases.
        native = source == "native-lifecycle"
        pid = row["worker_pid"]
        if native and row["stage"] == "obligation" and pid in obligation_completions:
            continue  # The completion packet supplies the exact elapsed time.
        timing = {k: row[k] for k in (*TIMING_FIELDS, "stage_id", "route", "k",
                                      "completion_ns", "censored_lower_ns", "delivery")
                  if row.get(k) is not None}
        snapshot = stage_censors.get((pid, row["stage_id"]))
        if snapshot and row["state"] != "censored":
            timing["stage_censored_snapshot"] = snapshot
        phases.append(dict(timing, record_type="native_lifecycle" if native else "legacy_stage",
                           worker_pid=pid, arm=arm_for.get(pid, ""), state=row["state"]))
    return compact(phases)


def winner_rollup_matches(archived):
    expected, delivered = {}, Counter()
    for line in archived.splitlines():
        if line.startswith("== "):
            cap = line.split()[1]
        elif line.startswith("        "):
            wins, arm = line.split(maxsplit=1)
            expected[cap, arm] = int(wins)
    for row in read(OUT / "winner-counts.tsv"):
        if row["run"] != "full":
            continue
        arm = row["arm"]
        if arm == "unreal:formula:spot-guarded-sparse":
            arm += f" ({row['route'].split('/', 1)[0]})"
        delivered[row["cap"], arm] += int(row["wins"])
    return dict(delivered) == expected


def ablation_rollup_matches(archived):
    expected = [tuple(cell.strip() for cell in line.split("|")[1:-1])
                for line in archived.splitlines()[2:]]
    fields = ("ablation", "solved_17", "lost_17", "recovered_120", "gained_17")
    delivered = [tuple(row[k] for k in fields) for row in read(OUT / "ablations.tsv")]
    return sorted(delivered) == sorted(expected)


def main():
    report = FINAL2 / "report"
    build_rows = load_tool(PHASE_TABLE).build_rows
    runs = ("full", *ABLATIONS, *(f"{a}-120" for a in ABLATIONS))
    tables = {name: FINAL2 / f"{name}.tsv" for name in runs}
    sources = {*tables.values(), report / "winners.py", report / "ablations.py",
               report / "final/winners.txt", report / "final/ablations.md",
               ROOT / "src/native_gr1_lift_arm.cc", ROOT / "src/symcount_arm.cc",
               ROOT / "src/solver/solver_invoker.cc", ROOT / "benchmarking/benchlib.py", ROOT / PHASE_TABLE}
    data = {name: read(path) for name, path in tables.items()}
    indexes = {}
    for name, rows in data.items():
        index = {(int(r["cap_s"]), r["instance"]): r for r in rows}
        if len(index) != len(rows):
            raise ValueError(f"{name}: duplicate cap and instance")
        indexes[name] = index
    full = {i: r["result"] for (cap, i), r in indexes["full"].items()
            if cap == 17 and r["result"] in SOLVED}

    losses, recovered, summary, issues = {}, {}, [], []
    for a in ABLATIONS:
        measured = {i: r["result"] for (c, i), r in indexes[a].items() if r["result"] in SOLVED}
        losses[a] = set(full) - measured.keys()
        reruns = {i: r for (_, i), r in indexes[a + "-120"].items()}
        recovered[a] = {i for i in losses[a] & reruns.keys() if reruns[i]["result"] == full[i]}
        missing, extra = losses[a] - reruns.keys(), reruns.keys() - losses[a]
        for finding, ids in (("loss without rerun", missing), ("rerun outside loss set", extra),
                             ("opposite 17s verdict", {i for i in measured.keys() & full.keys()
                                                      if measured[i] != full[i]}),
                             ("opposite 120s verdict", {i for i in losses[a] & reruns.keys()
                                                        if reruns[i]["result"] in SOLVED
                                                        and i not in recovered[a]})):
            issues.extend((a, "", i, finding) for i in sorted(ids))
        summary.append((a, len(measured), len(losses[a]), len(recovered[a]),
                        len(measured.keys() - full.keys()), len(missing), len(extra)))

    matrix, counts, lift, cap_statuses = [], Counter(), Counter(), Counter()
    for name, index in indexes.items():
        ablation = name.removesuffix("-120")
        for (cap, instance), row in sorted(index.items()):
            records = phase_records(FINAL2 / f"phases-{name}", row, sources)
            events = records.worker_events()
            winner = parent_winner(records)
            pid = winner.get("worker_pid")
            history = events.get(str(pid), [])
            arm = winner_identity(winner, history)
            route = winner_route(winner, arm, history)
            cap_status = ("decisive within cap" if float(row["seconds"]) <= cap else "decisive over cap"
                          ) if row["result"] in SOLVED else row["result"]
            cap_statuses[name, cap, cap_status] += 1
            if row["result"] in SOLVED:
                if str(winner.get("exit_code")) != row["exit_code"]:
                    route = "route unknown"
                    issues.append((name, cap, instance, "missing or conflicting parent winner exit"))
                elif route == "route unknown":
                    issues.append((name, cap, instance,
                                   f"route unknown; parent telemetry={winner.get('telemetry', '')}"))
                if cap_status == "decisive over cap":
                    issues.append((name, cap, instance, cap_status))
            elif winner:
                sidecar = tables[name].with_suffix(".tsv.memory.tsv")
                sources.add(sidecar)
                memory = next(r for r in read(sidecar) if r["scope_unit"] == row["scope_unit"])
                oom = json.loads(memory["scope_memory_events"] or "{}").get("oom_kill")
                issues.append((name, cap, instance, f"parent winner exit={winner.get('exit_code')}; "
                               f"run result={row['result']}; cgroup oom_kill={oom}"))
            if not records.processes:
                issues.append((name, cap, instance, "missing phase records"))
            worker_drops, dropped = worker_phase_drops(records)
            if dropped is None:
                issues.append((name, cap, instance, "incomplete durable worker drop counts"))
            observed_drops = sum(n for n in worker_drops.values() if n is not None)
            if observed_drops:
                issues.append((name, cap, instance, f"observed {observed_drops} dropped worker phase records"))
            if winner and arm:
                counts[name, cap, arm, route, row["result"], winner.get("proof_polarity", "")] += 1
                if "gr1" in arm:
                    lift[name, cap, route] += 1
            k_values = [k for e in history if type(
                k := (e.get("value") if e.get("key") == "k" else e.get("k"))) is int and k >= 0]
            generator = ",".join(sorted({e["phase"].removeprefix("lift_generator_") for e in history
                                        if e.get("phase", "").startswith("lift_generator_")}))
            if not generator and route.startswith("transferred"):
                generator = "unobserved"
            arm_for = {p: worker_identity(e) for p, es in events.items() for e in es
                       if e.get("event") == "worker_spec"}
            lost = instance in losses.get(ablation, ())
            recovery = ("yes" if instance in recovered[ablation] else "no") if lost else ""
            matrix.append((name, cap, instance, row["result"], row["seconds"], cap_status,
                           row["resource_reason"], arm, pid, winner.get("worker"),
                           winner.get("original_polarity", ""), winner.get("proof_polarity", ""),
                           route, winner.get("route", ""), winner.get("stage", ""), generator,
                           k_values[-1] if k_values else "", *details(records, events, arm_for),
                           phase_occurrences(records, arm_for, build_rows),
                           lost if name != "full" else "", recovery, dropped,
                           relative(records.directory)))
    write(OUT / "matrix.tsv", "run cap instance result seconds cap_status resource_reason winner "
          "winner_pid winner_worker original_polarity proof_polarity route recorded_route winner_stage "
          "lift_generator last_winner_k declines_by_arm observed_k_by_arm phase_occurrences "
          "lost_vs_full_17 recovered_at_120 worker_dropped_records phase_directory", matrix)
    write(OUT / "winner-counts.tsv", "run cap arm route result proof_polarity wins",
          ((*key, n) for key, n in sorted(counts.items())))
    write(OUT / "cap-status.tsv", "run cap cap_status rows",
          ((*key, n) for key, n in sorted(cap_statuses.items())))
    lift_rows = []
    for run, cap in [*sorted({(run, cap) for run, cap, _ in lift}), ("full", "all"), ("all", "all")]:
        routes = Counter()
        for (r, c, route), n in lift.items():
            if run in (r, "all") and cap in (c, "all"):
                routes[route] += n
        transferred = sum(n for route, n in routes.items() if route.startswith("transferred"))
        total = routes.total()
        lift_rows.append((run, cap, transferred, routes["direct target proof"], routes["route unknown"],
                          total, transferred / total if total else ""))
    write(OUT / "lift-wins.tsv", "run cap transferred direct unknown total transferred_fraction", lift_rows)
    write(OUT / "ablations.tsv", "ablation solved_17 lost_17 recovered_120 gained_17 missing_reruns extra_reruns",
          summary)
    checks = []
    for script, artifact, args, rollup, check in (
        ("winners.py", "winners.txt", ["phases-full", *map(str, CAPS)],
         "winner-counts.tsv", winner_rollup_matches),
        ("ablations.py", "ablations.md", ["."], "ablations.tsv", ablation_rollup_matches),
    ):
        replay = subprocess.check_output([sys.executable, "-sB", f"report/{script}", *args], cwd=FINAL2)
        archived = (report / "final" / artifact).read_bytes()
        byte_match = replay == archived
        rollup_match = check(archived.decode())
        checks.append((script, artifact, byte_match, rollup, rollup_match))
        if not byte_match:
            issues.append(("full", "", "", f"archived {artifact} differs from replay"))
        if not rollup_match:
            issues.append(("full", "", "", f"{rollup} totals differ from archived {artifact}"))
    write(OUT / "archive-checks.tsv", "script artifact byte_match delivered_rollup rollup_match", checks)
    write(OUT / "discrepancies.tsv", "run cap instance finding", issues)
    source_hashes(OUT, sources)


if __name__ == "__main__":
    main()
