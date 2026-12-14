#!/usr/bin/env python3
"""Adjudicate Acacia v1 observations against the other tools on the same input set."""

import argparse
from collections import defaultdict
from contextlib import nullcontext
import csv
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchlib import (SOLVED, clean_observation, load_runtime_manifest,  # noqa: E402
                      observation_matches_series, runtime_manifest_path)
from scope_memory import (MEMORY_COLUMNS, atomic_json, load_memory_sidecar,  # noqa: E402
                          positive_oom, recorded_memory_events)


def read_runs(path):
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        columns = reader.fieldnames or []
        if not {"instance", "solver_label", "result"} <= set(columns):
            raise ValueError(f"{path}: expected a campaign runs TSV")
        rows = list(reader)
    if any(None in row or None in row.values() for row in rows):
        raise ValueError(f"{path}: malformed campaign row")
    load_memory_sidecar(path, rows)
    return columns, rows, load_runtime_manifest(path)


def input_key(row, manifest):
    return row["instance"], manifest["inputs"][row["tlsf_file"]]


def adjudicate(row, answers, manifest):
    result = row["result"]
    if positive_oom(recorded_memory_events(row.get("scope_memory_events"))):
        return "MEMOUT", "scope-oom"
    if result not in SOLVED:
        return result, "runner-nondecisive"
    if not clean_observation(row, manifest):
        return "UNKNOWN", "failed-observation"
    if answers - {result}:
        return "UNKNOWN", "contradicted"
    if result in answers:
        return result, "confirmed"
    if result == "REALIZABLE":
        return "UNVERIFIED", "unverified"
    return result, "uncontradicted"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("v1", type=Path, help="Acacia v1 runs TSV with its memory sidecar")
    parser.add_argument("peers", type=Path, nargs="*", help="other tools' runs TSVs")
    parser.add_argument("--output", type=Path, help="write the adjudicated TSV and its series manifest")
    args = parser.parse_args()
    try:
        columns, rows, manifest = read_runs(args.v1)
        if (not manifest.get("v1") or manifest.get("matches") is not True
                or not all(observation_matches_series(row, manifest) for row in rows)):
            raise ValueError(f"{args.v1}: missing or invalid Acacia v1 series provenance")
        if "raw_result" in columns:
            raise ValueError(f"{args.v1}: expected raw observations")
        answers = defaultdict(set)
        for path in args.peers:
            _, peers, peer_manifest = read_runs(path)
            if peer_manifest.get("backend_sha256") == manifest.get("backend_sha256"):
                continue
            for peer in peers:
                if "raw_result" not in peer and clean_observation(peer, peer_manifest):
                    answers[input_key(peer, peer_manifest)].add(peer["result"])

        columns += [column for column in MEMORY_COLUMNS if column not in columns]
        if args.output and args.output.resolve() in {path.resolve() for path in [args.v1, *args.peers]}:
            raise ValueError("the adjudicated output must differ from the input TSVs")
        with args.output.open("w", newline="", encoding="utf-8") if args.output else nullcontext(sys.stdout) as stream:
            writer = csv.DictWriter(stream, [*columns, "raw_result", "adjudication_reason"],
                                    delimiter="\t", lineterminator="\n")
            writer.writeheader()
            for row in rows:
                result, reason = adjudicate(row, answers[input_key(row, manifest)], manifest)
                writer.writerow({**{column: row.get(column, "") for column in columns}, "result": result,
                                 "raw_result": row["result"], "adjudication_reason": reason})
        if args.output:
            atomic_json(runtime_manifest_path(args.output), manifest)
    except (OSError, ValueError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
