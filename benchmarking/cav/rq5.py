"""Measure 17 s worker coverage, worker RSS, cgroup peaks, and race CPU."""

from collections import defaultdict
from decimal import Decimal
import json
import math
from statistics import median
from typing import NamedTuple

from archive import (FINAL2, OUT, ROOT, SOLVED, parent_winner, phase_records, read, relative,
                     source_hashes, worker_identity, worker_phase_drops, write)
from scope_memory import MEMORY_KEYS, memory_observation, memory_sidecar  # noqa: E402

OUT = OUT / "rq5"


class Race(NamedTuple):
    peak: int | None
    oom_kill: int | None
    worker_tree_cpu: int | None
    total_race_cpu: int | None
    loser_cpu: int | None
    share: float | None
    specs: int
    reaps: int
    has_phase_records: bool


def distribution(values):
    if not values:
        return ("", "", "", "")
    values = sorted(values)
    return values[0], median(values), values[math.ceil(0.95 * len(values)) - 1], values[-1]


def usage(event):
    user, system = event.get("user_ns"), event.get("sys_ns")
    return None if user is None or system is None else user + system


def join_key(row):
    return tuple(row[k] for k in MEMORY_KEYS)


def main():
    raw = FINAL2 / "full.tsv"
    sidecar = memory_sidecar(raw)
    sources = {raw, sidecar, ROOT / "tests/check-worker-accounting.py", ROOT / "src/phase_records.hh",
               ROOT / "src/acacia-bonsai.cc", ROOT / "src/solver/bounded_subprocess.hh",
               ROOT / "benchmarking/benchlib.py", ROOT / "benchmarking/scope_memory.py"}
    sidecar_rows = [r for r in read(sidecar) if r["cap_s"] == "17"]
    memory = {join_key(r): r for r in sidecar_rows}
    if len(memory) != len(sidecar_rows):
        raise ValueError(f"{sidecar}: duplicate 17 s memory key")

    workers, races, issues = [], [], []
    by_arm, by_race = defaultdict(list), defaultdict(list)
    for row in read(raw):
        if row["cap_s"] != "17":
            continue
        instance, result = row["instance"], row["result"]
        mem = memory.pop(join_key(row), {})
        if not mem:
            issues.append((instance, "", "missing or inconsistent memory sidecar"))
        peak, peak_reason = memory_observation(mem, "scope_memory_peak_bytes")
        events = json.loads(mem.get("scope_memory_events") or "null")
        oom_kill = events.get("oom_kill") if events is not None else None
        if peak_reason:
            issues.append((instance, "", f"scope peak unavailable: {peak_reason}"))
        records = phase_records(FINAL2 / "phases-full", row, sources)
        worker_drops, dropped = worker_phase_drops(records)
        if dropped is None:
            issues.append((instance, "", "incomplete durable worker drop counts"))
        winners = parent_winner(records)
        winner_pid = winners.get("worker_pid")
        all_events = [(p.name, line, e) for p in records.processes for line, e in enumerate(p.events, 1)]
        parent_files = {name for name, _, e in all_events if e.get("event") == "worker_spec"}
        specs, reaps = {}, {}
        descendants = defaultdict(lambda: defaultdict(list))
        for name, line, e in all_events:
            event, pid = e.get("event"), e.get("worker_pid")
            items = {"worker_spec": specs, "worker_reap": reaps}.get(event)
            if items is not None:
                if pid in items:
                    raise ValueError(f"{records.directory}: duplicate {event} for {pid}")
                items[pid] = e
            if event in ("descendant_reap", "descendant_censored"):
                descendants[pid][e["descendant_pid"]].append((name, line, e))
        if (reaps.keys() | descendants.keys()) - specs.keys():
            issues.append((instance, "", "worker or descendant record without worker_spec"))
        winner_matches = winner_pid in specs and str(winners.get("exit_code")) == row["exit_code"]
        if result in SOLVED and not winner_matches:
            issues.append((instance, winner_pid, "decisive row lacks matching parent winner"))
        if winner_pid and result not in SOLVED:
            issues.append((instance, winner_pid, "parent winner on non-decisive row"))
        cpu_by_pid, recovered = {}, {}
        for pid, spec in sorted(specs.items(), key=lambda item: item[1]["worker"]):
            reap = reaps.get(pid)
            arm = worker_identity(spec)
            match = reap is not None and reap["start_mono_ns"] == spec["start_mono_ns"]
            if not match:
                issues.append((instance, pid, "missing or mismatched worker_reap"))
            if not arm:
                issues.append((instance, pid, "worker arm unknown"))
            if reap and reap["usage_scope"] != "wait4_includes_reaped_descendants":
                raise ValueError(f"{records.directory}: unexpected wait4 usage scope")
            reap = reap if match else {}
            rss = reap.get("peak_rss_kb")
            rss = rss if rss is not None and rss > 0 else None
            cpu = usage(reap)
            desc = descendants[pid]
            worker_reaps = supervisor_reaps = supervisor_cpu = unresolved = 0
            for descendant_pid, history in desc.items():
                worker_reap = supervisor_reap = supervisor_censored = None
                for name, line, event in history:
                    evidence = f"{name}:{line}"
                    if name in parent_files:
                        if event["event"] == "descendant_censored":
                            supervisor_censored = evidence
                        elif usage(event) is not None:
                            supervisor_reap = usage(event)
                    elif name == f"{pid}-final.jsonl" and event["event"] == "descendant_reap":
                        if usage(event) is not None:
                            worker_reap = usage(event), evidence
                if worker_reap is not None:
                    worker_reaps += 1
                    if supervisor_censored:
                        included_cpu, evidence = worker_reap
                        recovered[pid, descendant_pid] = included_cpu
                        issues.append((instance, pid, f"descendant {descendant_pid}: supervisor "
                                       f"descendant_censored {supervisor_censored}; worker descendant_reap "
                                       f"{evidence} already included {included_cpu} ns in worker wait4"))
                elif supervisor_reap is not None:
                    supervisor_reaps += 1
                    supervisor_cpu += supervisor_reap
                else:
                    unresolved += 1
                    issues.append((instance, pid, f"descendant {descendant_pid}: CPU unresolved"))
            cpu_by_pid[pid] = cpu + supervisor_cpu if cpu is not None and not unresolved else None
            if worker_drops[pid]:
                issues.append((instance, pid, f"{arm} dropped {worker_drops[pid]} phase records; "
                               "durable worker_reap present"))
            role = "no_winner" if not winner_pid else ("winner" if winner_pid == pid else "loser")
            reap_reason = reap.get("reason", "missing")
            by_arm[arm, result, role, reap_reason].append((match, rss, cpu, cpu_by_pid[pid]))
            by_arm[arm, "all", "all", "all"].append((match, rss, cpu, cpu_by_pid[pid]))
            workers.append((instance, result, arm, spec["worker"], pid, role, reap_reason,
                            reap.get("exit_code"), reap.get("signal"), rss, reap.get("user_ns"),
                            reap.get("sys_ns"), worker_reaps, supervisor_reaps, unresolved,
                            supervisor_cpu, cpu_by_pid[pid],
                            worker_drops[pid], relative(records.directory)))
        complete = bool(specs) and specs.keys() == reaps.keys() and all(
            t is not None for t in cpu_by_pid.values())
        worker_tree_cpu = sum(cpu_by_pid.values()) if complete else None
        race_cpu = int(Decimal(row["cpu_seconds"]) * 10**9) if row["cpu_seconds"] else None
        loser = (worker_tree_cpu - cpu_by_pid[winner_pid]
                 if complete and result in SOLVED and winner_matches else None)
        share = None
        if race_cpu is None or race_cpu <= 0 or (complete and worker_tree_cpu > race_cpu):
            issues.append((instance, "", "workload wait4 CPU missing or inconsistent with worker-tree CPU"))
        elif loser is not None:
            share = loser / race_cpu
        if instance == "test8_88f351a6.ltl" and (
            recovered.get((1285827, 1285837)), worker_tree_cpu, loser
        ) != (1519000, 54392000, 44691000):
            raise ValueError(f"{instance}: recovered descendant regression")
        winner_arm = worker_identity(specs[winner_pid]) if winner_pid in specs else ""
        races.append((instance, result, peak, mem.get("scope_memory_peak_source"),
                      peak_reason, oom_kill, len(specs), len(reaps), winner_arm, winner_pid,
                      worker_tree_cpu, race_cpu, loser, share, dropped))
        measurement = Race(peak, oom_kill, worker_tree_cpu, race_cpu, loser, share,
                           len(specs), len(reaps), bool(records.processes))
        by_race[result].append(measurement)
        by_race["all"].append(measurement)
    if memory:
        raise ValueError(f"{sidecar}: unmatched 17 s rows")

    arm_rows = []
    for (arm, outcome, role, reap_reason), group in sorted(by_arm.items()):
        rss = [r[1] for r in group if r[1] is not None]
        arm_rows.append((arm, outcome, role, reap_reason, len(group), sum(r[0] for r in group),
                         len(rss), sum(r[2] is not None for r in group),
                         sum(r[3] is not None for r in group), *distribution(rss)))
    memory_rows, cpu_rows = [], []
    for outcome, group in sorted(by_race.items()):
        peaks = [r.peak for r in group if r.peak is not None]
        worker_cpu = [r.worker_tree_cpu for r in group if r.worker_tree_cpu is not None]
        race_cpu = [r.total_race_cpu for r in group if r.total_race_cpu is not None]
        paired = [r for r in group if r.share is not None]
        race_ns, loser_ns = sum(r.total_race_cpu for r in paired), sum(r.loser_cpu for r in paired)
        memory_rows.append((outcome, len(group), len(peaks), sum(r.oom_kill is not None for r in group),
                            sum(bool(r.oom_kill) for r in group), *distribution(peaks)))
        cpu_rows.append((outcome, len(group), sum(r.has_phase_records for r in group),
                         len(worker_cpu), len(race_cpu), len(paired),
                         sum(r.specs for r in group), sum(r.reaps for r in group),
                         sum(worker_cpu), sum(race_cpu), sum(r.worker_tree_cpu for r in paired),
                         race_ns, loser_ns,
                         loser_ns / race_ns if race_ns else "",
                         *distribution([r.share for r in paired])))
    write(OUT / "workers.tsv", "instance race_result arm worker worker_pid role reap_reason exit_code "
          "signal wait4_peak_rss_kib worker_wait4_user_ns worker_wait4_system_ns worker_reaped_descendants "
          "supervisor_reaped_descendants unresolved_descendant_cpu_count supervisor_reaped_descendant_cpu_ns "
          "worker_tree_cpu_ns worker_dropped_records phase_directory", workers)
    write(OUT / "races.tsv", "instance result scope_peak_bytes scope_peak_source scope_peak_missing_reason "
          "oom_kill worker_specs worker_reaps winner winner_pid worker_tree_cpu_ns total_race_cpu_ns "
          "loser_worker_tree_cpu_ns loser_share_of_total_race_cpu worker_dropped_records", races)
    write(OUT / "arm-telemetry.tsv", "arm race_result role reap_reason specs matched_reaps "
          "wait4_rss_rows worker_wait4_cpu_rows worker_tree_cpu_rows "
          "min_wait4_rss_kib median_wait4_rss_kib p95_wait4_rss_kib max_wait4_rss_kib",
          arm_rows)
    write(OUT / "scope-peaks.tsv", "result races scope_peak_rows memory_events_rows oom_kill_rows "
          "min_bytes median_bytes p95_bytes max_bytes", memory_rows)
    write(OUT / "race-cpu.tsv", "result races phase_records_races complete_worker_tree_cpu_races "
          "observed_total_race_cpu_races decisive_races_with_loser_share worker_specs worker_reaps "
          "all_observed_worker_tree_cpu_ns all_observed_total_race_cpu_ns paired_worker_tree_cpu_ns "
          "paired_total_race_cpu_ns paired_loser_worker_tree_cpu_ns weighted_loser_share_of_total_race_cpu "
          "min_loser_share_of_total_race_cpu median_loser_share_of_total_race_cpu "
          "p95_loser_share_of_total_race_cpu max_loser_share_of_total_race_cpu", cpu_rows)
    write(OUT / "discrepancies.tsv", "instance worker_pid finding", issues)
    source_hashes(OUT, sources)


if __name__ == "__main__":
    main()
