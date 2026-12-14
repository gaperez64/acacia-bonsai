import csv
from pathlib import Path
import subprocess
import sys

import pytest

BENCHMARKING = Path(__file__).resolve().parents[2] / "benchmarking"
sys.path.insert(0, str(BENCHMARKING))
from benchlib import load_tool, runtime_manifest_path  # noqa: E402
from scope_memory import atomic_json, write_memory_sidecar  # noqa: E402

coverage = load_tool("benchmarking/run-syntcomp26-coverage.py")
ADJUDICATE = BENCHMARKING / "cav/adjudicate-v1.py"


@pytest.fixture
def save_runs(tmp_path):
    def save(name, changes, backend, *, is_v1=False):
        path = tmp_path / f"{name}.tsv"
        digest = ("1" if is_v1 else "2") * 64
        tlsf = "fixture.tlsf" if is_v1 else "renamed.tlsf"
        manifest = dict(series_digest=digest, backend_sha256=backend * 64, matches=True,
                        v1=is_v1, inputs={tlsf: "1" * 64, "changed.tlsf": "0" * 64})
        observed = changes.get("result", "REALIZABLE")
        row = dict.fromkeys(coverage.OUTPUT_COLUMNS, "")
        row.update(solver_label="same-label", instance="fixture", tlsf_file=tlsf,
                   binary_sha256=digest, scope_unit=f"{name}.scope", cap_s="17",
                   expectation_source="none", seconds="0.1", run_index="0", stdout_bytes="16",
                   exit_code={"REALIZABLE": "0", "UNREALIZABLE": "1"}.get(observed, "2"),
                   scope_memory_events='{"oom":0,"oom_kill":0}', timed_out="false",
                   series_digest=digest, reported_verdict=observed, result=observed)
        row.update(changes)
        coverage.atomic_write_tsv(path, [*coverage.OUTPUT_COLUMNS, *coverage.CAMPAIGN_COLUMNS], [row])
        write_memory_sidecar(path, [row])
        atomic_json(runtime_manifest_path(path), manifest)
        return path

    return save


@pytest.mark.parametrize("v1,peer,backend,result,reason", [
    ({}, {}, "b", "REALIZABLE", "confirmed"),
    ({}, {}, "a", "UNVERIFIED", "unverified"),
    ({}, {}, "", "UNVERIFIED", "unverified"),
    ({}, {"series_digest": "wrong"}, "b", "UNVERIFIED", "unverified"),
    ({}, {"tlsf_file": "changed.tlsf"}, "b", "UNVERIFIED", "unverified"),
    ({}, {"result": "UNREALIZABLE"}, "b", "UNKNOWN", "contradicted"),
    ({"result": "UNREALIZABLE"}, {}, "b", "UNKNOWN", "contradicted"),
    ({"result": "UNREALIZABLE"}, {}, "a", "UNREALIZABLE", "uncontradicted"),
    ({}, {"scope_memory_events": ""}, "b", "UNVERIFIED", "unverified"),
    ({}, {"scope_memory_events": '{"oom":1,"oom_kill":0}'}, "b", "UNVERIFIED", "unverified"),
    ({}, {"stdout_bytes": "0"}, "b", "UNVERIFIED", "unverified"),
    ({}, {"exit_code": "1"}, "b", "UNVERIFIED", "unverified"),
    ({}, {"timed_out": "true"}, "b", "UNVERIFIED", "unverified"),
    ({"timed_out": "true", "exit_code": "124"}, {}, "b", "UNKNOWN", "failed-observation"),
    ({"exit_code": "1"}, {}, "b", "UNKNOWN", "failed-observation"),
    ({"reported_verdict": "UNREALIZABLE"}, {}, "b", "UNKNOWN", "failed-observation"),
    ({"resource_reason": "memory"}, {}, "b", "UNKNOWN", "failed-observation"),
    ({"scope_memory_events": ""}, {}, "b", "UNKNOWN", "failed-observation"),
    ({"scope_memory_events": '{"oom":1}'}, {}, "b", "MEMOUT", "scope-oom"),
    ({"scope_memory_events": '{"oom_kill":1}'}, {}, "b", "MEMOUT", "scope-oom"),
    ({"scope_memory_events": '{"oom_group_kill":1}', "result": "TIMEOUT"}, {},
     "b", "MEMOUT", "scope-oom"),
    ({"result": "UNKNOWN"}, {}, "b", "UNKNOWN", "runner-nondecisive"),
])
def test_adjudicate_v1_campaign(tmp_path, save_runs, v1, peer, backend, result, reason):
    v1_runs = save_runs("v1", v1, "a", is_v1=True)
    peer_runs = save_runs("peer", peer, backend)
    output = tmp_path / "adjudicated.tsv"
    subprocess.run([sys.executable, ADJUDICATE, v1_runs, peer_runs, "--output", output],
                   check=True, timeout=5)
    row, = coverage.load_output(output)
    assert (row["raw_result"], row["result"], row["adjudication_reason"]) == (
        v1.get("result", "REALIZABLE"), result, reason)
    assert runtime_manifest_path(output).read_bytes() == runtime_manifest_path(v1_runs).read_bytes()
    if result in coverage.DECISIVE_RESULTS:
        for field, value in [("timed_out", "true"), ("adjudication_reason", "unverified"),
                             ("stdout_bytes", "0")]:
            with output.open() as stream:
                columns = next(csv.reader(stream, delimiter="\t"))
            coverage.atomic_write_tsv(output, columns, [{key: row[key] for key in columns} | {field: value}])
            with pytest.raises(coverage.CoverageError, match="invalid decisive CAV observation"):
                coverage.load_output(output)


@pytest.mark.parametrize("field", ["backend_sha256", "inputs"])
def test_incomplete_saved_identities_are_rejected_by_adjudication_and_reporting(tmp_path, save_runs, field):
    v1_runs = save_runs("v1", {}, "a", is_v1=True)
    peer_runs = save_runs("peer", {}, "b")
    output = tmp_path / "adjudicated.tsv"
    cmd = [sys.executable, ADJUDICATE, v1_runs, peer_runs, "--output", output]
    subprocess.run(cmd, check=True, timeout=5)
    row, = coverage.load_output(output)
    assert row["adjudication_reason"] == "confirmed"

    manifest = coverage.load_runtime_manifest(v1_runs)
    if field == "inputs":
        manifest["inputs"]["fixture.tlsf"] = ""
        peer_manifest = coverage.load_runtime_manifest(peer_runs)
        peer_manifest["inputs"]["renamed.tlsf"] = ""
        atomic_json(runtime_manifest_path(peer_runs), peer_manifest)
    else:
        manifest[field] = ""
    atomic_json(runtime_manifest_path(v1_runs), manifest)
    result = subprocess.run(cmd, capture_output=True, timeout=5)
    assert result.returncode == 2 and b"invalid Acacia v1 series provenance" in result.stderr

    atomic_json(runtime_manifest_path(output), manifest)
    with pytest.raises(coverage.CoverageError, match="missing or invalid CAV provenance"):
        coverage.load_output(output)
