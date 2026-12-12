"""Shared paths and joins for the CAV archive analyses."""

import csv
import hashlib
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarking"))
from benchlib import (  # noqa: E402
    CACTUS_SOLVED_RESULTS,
    load_phase_records,
    load_tool as load_tool,
    phase_record_dir,
)

SOLVED = CACTUS_SOLVED_RESULTS

ARCHIVES = ROOT.parent / "archives"
OUT = ROOT / "_bm-logs.cav-archive-20261211"
CAPS = (17, 60, 120)
SERIES = {
    "master": "master 9032c73",
    "rc": "v2.10.0 RC",
    "semml": "SemML",
    "ltlsynt": "ltlsynt 2.16",
    "acacia-v1": "Acacia v1",
}


def archive(name):
    return ARCHIVES / name / f"_bm-logs.{name}"


FINAL2 = archive("final2-20261130")
BASE = archive("base120-20261129")
FINAL = archive("final-20261120")
BASE_SOURCE = {"ltlsynt": "ltlsynt216", "acacia-v1": "tacas23"}
LEGACY = {
    "backward": "real:small:backward",
    "spot-guarded-sparse": "unreal:formula:spot-guarded-sparse",
}
ADJUDICATIONS = {
    "base120": BASE / "release-adjudicated/adjudication-all.tsv",
    "threeway": BASE / "archive/3way/adjudication.tsv",
}


def relative(path, start=ROOT):
    return os.path.relpath(path, start)


def plot_csv(series, cap):
    folder = "csv" if series == "master" else "archived"
    return FINAL2 / f"report/{folder}/{series}-{cap}.csv"


def observations(series):
    if series in BASE_SOURCE:
        name = BASE_SOURCE[series]
        return [BASE / f"archive/3way/{name}-{cap}.tsv" for cap in CAPS[:2]] + [
            BASE / f"run/{name}-120.tsv"
        ]
    return [{
        "master": FINAL2 / "full.tsv",
        "rc": FINAL / "new/full.tsv",
        "semml": FINAL / "semml/semml.tsv",
    }[series]]


def sha(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def read(path):
    with path.open(newline="") as handle:
        return list(csv.DictReader(handle, delimiter="," if path.suffix == ".csv" else "\t"))


def write(path, fields, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t", lineterminator="\n")
        writer.writerow(fields.split())
        writer.writerows(rows)


def source_hashes(out, paths):
    write(out / "sources.tsv", "path sha256",
          ((relative(path), sha(path)) for path in sorted(set(paths))))


def adjudications():
    result = {}
    for name, path in ADJUDICATIONS.items():
        for line, row in enumerate(read(path), 2):
            key = row["instance"], int(row["cap_s"])
            result.setdefault(key, []).append((f"{name}:{line}", row))
    return result


def phase_records(root, row, sources):
    directory = phase_record_dir(root, *(row[k] for k in (
        "solver_label", "cap_s", "instance", "run_index")))
    records = load_phase_records(directory)
    sources.update(directory / p.name for p in records.processes)
    return records


def worker_phase_drops(records):
    specs, reaps = {}, {}
    for process in records.processes:
        for event in process.events:
            kind = event.get("event")
            if kind == "worker_spec":
                specs[event["worker_pid"]] = event["start_mono_ns"]
            elif kind == "worker_reap" and process.name.endswith("-final.jsonl"):
                reaps[event["worker_pid"], event["start_mono_ns"]] = event.get("dropped_records")
    drops = {pid: reaps.get((pid, start)) for pid, start in specs.items()}
    if not drops or None in drops.values() or any(specs.get(pid) != start for pid, start in reaps):
        return drops, None
    return drops, sum(drops.values())


def worker_identity(spec):
    kind = spec.get("kind", "")
    return LEGACY.get(spec.get("requested_backend"), "") if kind == "legacy" else kind


def parent_winner(records):
    winners = [e for p in records.processes for e in p.events if e.get("event") == "parent_winner"]
    if len(winners) > 1:
        raise ValueError(f"{records.directory}: multiple parent_winner records")
    return winners[0] if winners else {}


def winner_identity(winner, events):
    spec = next((e for e in events if e.get("event") == "worker_spec"
                 and e["worker"] == winner.get("worker")), {})
    return worker_identity(spec)


def winner_route(winner, arm, events):
    route = winner.get("route")
    if not arm or route in (None, "", "unknown", "dispatch") or winner.get("telemetry") != "complete":
        return "route unknown"
    if arm.startswith("unreal:formula:spot-guarded-sparse"):
        construction = [e["value"] for e in events if e.get("key") == "construction_result"]
        provider = {"used": "closure-recurrence graph", "fallback": "Spot fallback"}
        lane = provider.get(construction[-1], "route unknown") if construction else "direct checks"
        if lane == "route unknown" or (not construction and winner.get("dropped_records")):
            return "route unknown"
        route = f"{lane}/{route}"
    if "gr1" in arm:
        route = {"R": "transferred system seed/fold proof", "U": "transferred environment seed/fold proof",
                 "direct": "direct target proof"}.get(route, "route unknown")
    if arm == "both:symcount:spot":
        route = {"verified": "encoded count", "symcount": "physical count"}.get(
            winner.get("stage"), "route unknown")
    return route
