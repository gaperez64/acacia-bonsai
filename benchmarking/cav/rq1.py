"""Replay the archived cactus recipe and audit its inputs and rendered curves."""

from collections import Counter
import json
import hashlib
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from archive import (BASE, BASE_SOURCE, CAPS, FINAL, FINAL2, OUT, ROOT, SERIES, SOLVED, adjudications,
                     ADJUDICATIONS, load_tool, observations, plot_csv, read, relative, sha,
                     source_hashes, write)

CACTUS = ROOT / "benchmarking/cactus-report.py"
REPORT = FINAL2 / "report"
OUT = OUT / "rq1"


def figure_hash(path):
    # The PDF includes the plotted paths. Ignore only the generated timestamp.
    data = re.sub(rb"/CreationDate \([^)]*\)", b"/CreationDate ()", path.read_bytes())
    return hashlib.sha256(data).hexdigest()


def upstream_csv(series, cap):
    if series in BASE_SOURCE:
        return BASE / f"release-adjudicated/{BASE_SOURCE[series]}-{cap}.csv"
    if series in ("rc", "semml"):
        name = "new" if series == "rc" else series
        return FINAL / f"report/csv/{name}-{cap}.csv"
    return plot_csv(series, cap)


def machine(raw, sources):
    setup = (FINAL2 / "setup.log", FINAL / "new/setup.log", BASE / "build-v26.log")
    sources.update(setup)
    arch = {relative(path): re.findall(r"^Host machine cpu family: (\S+)", path.read_text(), re.M)[0]
            for path in setup}
    sensor_log = BASE / "run/temperature.tsv"
    driver = BASE / "driver/campaign.py"
    sources.update((sensor_log, driver))
    gate = re.search(r"^        ready = 0 < value <= (\d+) and elapsed <= (\d+)$",
                     driver.read_text(), re.M)
    if gate is None:
        raise ValueError(f"{driver}: thermal launch predicate not found")
    max_millidegrees_c, max_wait_s = map(int, gate.groups())
    unknown = dict.fromkeys(("lscpu", "hostname", "cpu_model", "cpu_vendor", "cpu_family",
                             "cpu_stepping", "microcode", "logical_cpus", "online_cpus",
                             "physical_cores", "threads_per_core", "sockets", "numa_nodes",
                             "cache_sizes", "cpu_flags", "ram_bytes", "kernel_release",
                             "scaling_driver", "scaling_governor", "frequency_min_khz",
                             "frequency_max_khz", "boost", "energy_performance_preference",
                             "effective_affinity", "effective_cpu_quota"), "unrecoverable")
    return {
        **unknown,
        "architecture_from_meson_build_logs": arch,
        "scope_settings_from_raw_rows": {
            series: {field: sorted({row[field] for _, _, row in rows if row[field]})
                     or "unrecorded" for field in
                     ("memory_max", "memory_swap_max", "allowed_cpus", "cpu_quota")}
            for series, rows in raw.items()
        },
        "baseline_120s_temperature_gate": {"max_millidegrees_c": max_millidegrees_c, "max_wait_s": max_wait_s,
                                          "source": relative(driver), "log": relative(sensor_log)},
    }


def audit_acacia(raw, plots, sources):
    stages = {}
    findings = []
    for path in observations("acacia-v1"):
        sidecar = Path(f"{path}.memory.tsv")
        sources.add(sidecar)
        def key(row):
            return tuple(row[k] for k in
                         ("instance", "cap_s", "run_index", "scope_unit", "binary_sha256"))
        evidence = {key(r): r for r in read(sidecar)}
        for src, _, row in raw:
            if src != path:
                continue
            mem = evidence.pop(key(row), {})
            events = json.loads(mem.get("scope_memory_events") or "null")
            peak = int(mem.get("scope_memory_peak_bytes") or 0)
            oom = events.get("oom_kill") if events is not None else None
            if (oom is None or mem.get("scope_memory_events_source") != "cgroup-v2/memory.events"
                or mem.get("scope_memory_peak_bytes") != row["scope_memory_peak_bytes"]):
                findings.append(("acacia-v1", row["cap_s"], row["instance"], "memory evidence mismatch"))
            if row["result"] == "REALIZABLE" and bool(oom) != (peak >= 0.99 * 8 * 2**30):
                findings.append(("acacia-v1", row["cap_s"], row["instance"], "OOM and archived peak rule differ"))
            stages[row["instance"], int(row["cap_s"])] = (row, oom, peak)
        if evidence:
            raise ValueError(f"{sidecar}: unmatched sidecar keys")

    logged = adjudications()
    launch_results = {17: {i: row["result"] for (i, cap), (row, _, _) in stages.items() if cap == 17}}
    audits = []
    for cap, prev_cap in zip(CAPS, (None, *CAPS)):
        raw_release = (BASE / f"archive/3way/tacas23-{cap}.csv" if cap < 120
                       else BASE / "release/tacas23-120.csv")
        sources.add(raw_release)
        release_rows = read(raw_release)
        if cap == 60:
            launch_results[60] = {r["instance"]: r["result"] for r in release_rows}
        for pre in release_rows:
            instance = pre["instance"]
            final = plots["acacia-v1", cap][instance]
            measured = (instance, cap) in stages
            prev_launch = prev_final = ""
            if prev_cap is not None:
                prev_launch = launch_results[prev_cap][instance]
                prev_final = plots["acacia-v1", prev_cap][instance].result
                for basis, result in (("historical launch input", prev_launch),
                                      ("final adjudicated table", prev_final)):
                    if measured != (result not in SOLVED):
                        finding = "unexpected rerun" if measured else "missing rerun"
                        findings.append(("acacia-v1", cap, instance,
                                         f"{finding} versus {basis} at {prev_cap} s ({result}); "
                                         f"prior launch={prev_launch}, prior final={prev_final}"))
            attempts = [(c, *stages[instance, c]) for c in CAPS
                        if c <= cap and (instance, c) in stages]
            void = [(c, row, oom, peak) for c, row, oom, peak in attempts
                    if row["result"] == "REALIZABLE" and oom]
            valid = next(((c, row) for c, row, oom, _ in attempts
                          if row["result"] in SOLVED and not (row["result"] == "REALIZABLE" and oom)), None)
            expected = (pre["result"], float(pre["seconds"]), pre["exit"])
            change_stage = None
            if void and valid:
                c, row = valid
                expected = row["result"], float(row["seconds"]), row["exit_code"]
                if expected != (pre["result"], float(pre["seconds"]), pre["exit"]):
                    change_stage = c
            elif void and pre["result"] != "RESOURCE_LIMIT":
                expected = ("RESOURCE_LIMIT", float(pre["seconds"]), "2")
                change_stage = void[0][0]
            entries = logged.get((instance, cap), [])
            newer = [(identifier, r) for identifier, r in entries if identifier.startswith("base120:")]
            signature = [(int(r["stage_cap_s"]), r["reported"], r["adjudicated"]) for _, r in newer]
            wanted = [(change_stage, pre["result"], expected[0])] if change_stage else []
            legacy_ok = all(void and r["reported"] == "REALIZABLE" and r["adjudicated"] == "RESOURCE_LIMIT"
                            and pre["result"] == "RESOURCE_LIMIT"
                            for identifier, r in entries if identifier.startswith("threeway:"))
            raw_status = (valid[1]["result"] if valid else
                          "RESOURCE_LIMIT" if void else attempts[-1][1]["result"])
            check = (
                signature == wanted and legacy_ok and final.result == raw_status
                and (final.result, final.seconds, final.exit) == expected
                and (not valid or final.seconds == float(valid[1]["seconds"]))
            )
            if not check:
                findings.append(("acacia-v1", cap, instance, "adjudication replay mismatch"))
            audits.append((cap, instance, pre["result"], pre["seconds"], final.result, final.seconds,
                           expected[0], raw_status, valid[0] if valid else "", change_stage,
                           json.dumps([(c, oom, peak) for c, _, oom, peak in void]),
                           ",".join(identifier for identifier, _ in entries), "match" if check else "DIFF",
                           measured, prev_cap, prev_launch, prev_final))
    write(OUT / "acacia-v1-audit.tsv",
          "cap instance pre_result pre_seconds final_result final_seconds expected_result "
          "raw_derived_result first_valid_stage change_stage void_stages_oom_kill_peak_bytes "
          "adjudication_id check measured_at_cap previous_cap previous_launch_result "
          "previous_final_result", audits)
    return findings


def main():
    cactus = load_tool("benchmarking/cactus-report.py")
    sources = {CACTUS, REPORT / "build.sh", REPORT / "derive.py", BASE / "adjudicate.py",
               ROOT / "benchmarking/benchlib.py", *ADJUDICATIONS.values()}
    OUT.mkdir(parents=True, exist_ok=True)
    stage = OUT / "report"
    for folder in ("csv", "final"):
        (stage / folder).mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=OUT) as work:
        work = Path(work)
        (work / "full.tsv").symlink_to(FINAL2 / "full.tsv")
        (work / "report").mkdir()
        for folder in ("csv", "final"):
            (work / "report" / folder).symlink_to(stage / folder, target_is_directory=True)
        (work / "report/archived").symlink_to(REPORT / "archived", target_is_directory=True)
        subprocess.run([sys.executable, "-sB", "report/derive.py", relative(work, FINAL2)],
                       cwd=FINAL2, check=True)

    comparisons, curve_checks, points, status, findings = [], [], [], [], []
    raw = {}
    plots = {}
    for series in SERIES:
        raw[series] = [(path, line, row) for path in observations(series)
                       for line, row in enumerate(read(path), 2)]
        sources.update(observations(series))
    for cap in CAPS:
        args = []
        for series, label in SERIES.items():
            src = plot_csv(series, cap)
            current = stage / f"csv/master-{cap}.csv" if series == "master" else src
            args.extend(["--csv", f"{label}={relative(current, FINAL2)}"])
            old, new = cactus.load_csv(src), cactus.load_csv(current)
            plots[series, cap] = new
            upstream = upstream_csv(series, cap)
            sources.update((src, upstream))
            comparisons.append((cap, f"{series}.csv", relative(src), old.raw_dataset_hash,
                                new.raw_dataset_hash, old.raw_dataset_hash == new.raw_dataset_hash))
            if upstream != src:
                upstream_hash = sha(upstream)
                comparisons.append((cap, f"{series}.csv upstream", relative(upstream), upstream_hash,
                                    old.raw_dataset_hash, upstream_hash == old.raw_dataset_hash))
            if old != new:
                findings.append((series, cap, "", "CSV rows differ"))
            data_match = cactus.cactus_seconds(old) == cactus.cactus_seconds(new)
            if not data_match:
                findings.append((series, cap, "", "sorted cactus times differ"))
            series_points = sorted((r.seconds, i) for i, r in new.items() if r.solved)
            curve_checks.append((cap, series, len(series_points), data_match))
            points.extend((series, cap, rank, i, sec) for rank, (sec, i) in enumerate(series_points, 1))
            for line, r in enumerate(read(src), 2):
                status.append(("plot_csv", series, relative(src), line, r["instance"], cap,
                               r["result"], r["seconds"], r["exit"], ""))
        subprocess.run([sys.executable, "-sB", relative(CACTUS, FINAL2), *args,
                        "--title", f"SYNTCOMP26 (1,524 inputs), {cap} s cap", "--timeout", str(cap),
                        "--out-prefix", relative(stage / f"final/cactus-{cap}", FINAL2),
                        "--markdown", relative(stage / f"final/table-{cap}.md", FINAL2)],
                       cwd=FINAL2, check=True)
        table = (stage / f"final/table-{cap}.md").read_text()
        archive_table = (REPORT / f"final/table-{cap}.md").read_text()
        for s in SERIES:
            if plots[s, cap].raw_dataset_hash not in archive_table or plots[s, cap].raw_dataset_hash not in table:
                findings.append((s, cap, "", "raw dataset hash missing from a report table"))
        for name in (f"table-{cap}.md", f"vs-rc-{cap}.txt", f"cactus-{cap}.pdf", f"cactus-{cap}.png"):
            old = REPORT / "final" / name
            sources.add(old)
            a, b = sha(old), sha(stage / "final" / name)
            comparisons.append((cap, name, relative(old), a, b, a == b))
            if old.suffix == ".pdf":
                a, b = figure_hash(old), figure_hash(stage / "final" / name)
                comparisons.append((cap, f"{name} excluding CreationDate", relative(old), a, b, a == b))

    for series, rows in raw.items():
        for path, line, r in rows:
            cap, i = int(r["cap_s"]), r["instance"]
            final = plots[series, cap][i]
            status.append(("raw_stage", series, relative(path), line, i, cap, r["result"],
                           r["seconds"], r["exit_code"], final.result))
    findings.extend(audit_acacia(raw["acacia-v1"], plots, sources))
    write(OUT / "points.tsv", "series cap rank instance time", points)
    write(OUT / "status.tsv", "row_type series source line instance cap result seconds exit final_at_cap", status)
    write(OUT / "comparisons.tsv", "cap artifact archived_path archived_sha256 input_or_replay_sha256 byte_match",
          comparisons)
    write(OUT / "figure-data.tsv", "cap series points sorted_times_match", curve_checks)
    findings.extend(("", cap, name, "bytes differ") for cap, name, _, _, _, match in comparisons
                    if not match)
    write(OUT / "discrepancies.tsv", "series cap instance_or_artifact finding", findings)
    write(OUT / "raw-to-final-counts.tsv", "series cap raw_result final_at_cap rows",
          ((*key, n) for key, n in sorted(Counter(
              (r[1], r[5], r[6], r[9]) for r in status if r[0] == "raw_stage").items())))
    (OUT / "machine.json").write_text(json.dumps(machine(raw, sources), indent=2) + "\n")
    source_hashes(OUT, sources)


if __name__ == "__main__":
    main()
