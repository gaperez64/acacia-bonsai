"""Exercise the audit CLI with fake binaries and no systemd calls."""

import csv
from dataclasses import replace
import hashlib
import importlib.util
import json
from pathlib import Path
import sys

import pytest


SCRIPT = Path(__file__).resolve().parents[2] / "benchmarking/cav/audit-exclusive.py"
spec = importlib.util.spec_from_file_location("audit_exclusive", SCRIPT)
audit = importlib.util.module_from_spec(spec)
spec.loader.exec_module(audit)

FAKE = '''
import os
import pathlib
import signal
import sys

name = pathlib.Path(sys.argv[0]).name
args = sys.argv[1:]
if name == "ldd":
    tool = pathlib.Path(args[0])
    release = {
        "acacia": os.environ.get("AUDIT_FAKE_ACACIA_SPOT", "2.17.0.dev"),
        "ltlsynt": "2.17.0.dev",
        "checker": os.environ.get("AUDIT_FAKE_CHECKER_SPOT", "2.17.2"),
    }[tool.name]
    if tool.is_file() and not (
        tool.name == "ltlsynt" and os.environ.get("AUDIT_FAKE_LTLSYNT_NO_LINKAGE")
    ):
        lib = tool.parent / release / "libspot.so.0"
        print(f"\tlibspot.so.0 => {lib} (0x123)")
    sys.exit(0)
if args == ["--version"]:
    print("ltlsynt (spot) 2.17.0.dev" if name == "ltlsynt" else name + " fake v1")
    sys.exit(2 if name == "acacia" else 0)
if name == "acacia":
    flag, spec, output_flag, controller = args
    assert (flag, output_flag) == ("-T", "-s")
    instance = pathlib.Path(spec).stem
    if instance != "g-no-controller":
        pathlib.Path(controller).write_text("aag 0 0 0 0 0\\n")
    print("REALIZABLE")
    sys.exit(1 if instance == "i-synth-failed" else 0)
elif name == "checker":
    spec, controller = args
    circuit = pathlib.Path(controller).read_text()
    assert circuit.startswith("aag ")
    source = pathlib.Path(spec)
    if source.name == "spot-atom-names.tlsf":
        assert "OUTPUTS { TRUE; }" in source.read_text()
        assert circuit.splitlines()[3] == "0"
        if os.environ.get("AUDIT_FAKE_BAD_CHECKER"):
            print("verified")
            sys.exit(0)
        print("failed_verification")
        sys.exit(1)
    if source.stem == "h-crash":
        print("verified", flush=True)
        os.kill(os.getpid(), signal.SIGKILL)
    outcomes = {"b-unsupported": ("verify_unsupported", 3),
                "c-wrong-exit": ("verified", 1), "x-rejected": ("failed_verification", 1)}
    msg, code = outcomes.get(source.stem, ("verified", 0))
    print(msg)
    sys.exit(code)
else:
    flag, spec, decision_flag = args
    assert (flag, decision_flag) == ("--tlsf", "--realizability")
    instance = pathlib.Path(spec).stem
    if instance == "x-spot-conflict":
        print("REALIZABLE")
        sys.exit(0)
    print("UNREALIZABLE")
    if instance == "e-mixed":
        print("system model, but TARGET declares Moore", file=sys.stderr)
    sys.exit(1)
'''


def read_table(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def write_table(path, columns, rows, sep="\t"):
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=columns, delimiter=sep, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    return path


@pytest.fixture
def setup_audit(tmp_path, monkeypatch):
    paths = {name: tmp_path / name for name in audit.TOOL_NAMES}
    for path in (*paths.values(), tmp_path / "ldd"):
        path.write_text(f"#!{sys.executable}\n{FAKE}")
        path.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    for directory, release in (
        ("2.17.0.dev", "2.17.0.dev"), ("2.17.2", "2.17.2"),
        ("spot-copy", "2.17.0.dev"), ("unknown", ""),
    ):
        library = tmp_path / directory / "libspot.so.0.0.0"
        library.parent.mkdir()
        library.touch()
        library.with_name("libspot.so.0").symlink_to(library.name)
        if release:
            package = library.parent / "pkgconfig" / "libspot.pc"
            package.parent.mkdir()
            package.write_text(f"Version: {release}\n")

    calls = []

    def setup(campaign_rows, *, identity="manifest", scope_calls=None, control_min_cap=0):
        def scope(command, cap, memory, swap, *, env, **kwargs):
            name = Path(command[0]).name
            assert (memory, swap) == ("8G", "0")
            source = Path(command[1 if name == "checker" else 2])
            if scope_calls is not None:
                scope_calls.append((name, source.stem, cap))
            if name != "checker" or source.name != "spot-atom-names.tlsf":
                assert source.parent == tmp_path
                calls.append((name, source.stem))
            run = audit.run_process_group(command, 5, env=env)
            timed_out = ((source.stem == "f-timeout" and cap <= 600)
                         or (source.stem == "spot-atom-names" and cap < control_min_cap))
            return replace(run, timed_out=timed_out,
                           scope_memory_events='{"oom": 0, "oom_kill": 0}',
                           scope_memory_events_missing_reason="")

        monkeypatch.setattr(audit, "run_systemd_scope", scope)
        inputs = {}
        for instance, _, _ in campaign_rows:
            source = tmp_path / f"{instance}.tlsf"
            source.write_bytes(f"//STATUS: unrealizable\r\n// {instance}\r\n".encode())
            inputs[source.name] = hashlib.sha256(source.read_bytes()).hexdigest()
        mapping = write_table(tmp_path / "sources.tsv", ("instance", "tlsf"), [
            {"instance": f"{Path(source).stem}.ltl", "tlsf": source} for source in inputs
        ])
        columns = ("instance", "cap_s", "result", "tlsf_file", "series_digest", "tlsf_sha256")
        corpus = write_table(tmp_path / "acacia-corpus.tsv", columns, [
            {"instance": f"{instance}.ltl", "cap_s": cap, "result": verdict,
             "tlsf_file": f"{instance}.tlsf", "series_digest": "a" * 64 if identity == "manifest" else "",
             "tlsf_sha256": inputs[f"{instance}.tlsf"] if identity == "row" else ""}
            for instance, cap, verdict in campaign_rows
        ])
        if identity == "manifest":
            corpus.with_name(f"{corpus.stem}-runtime.sha256.json").write_text(json.dumps({
                "matches": True, "series_digest": "a" * 64, "backend_sha256": "b" * 64,
                "inputs": inputs,
            }))
        rq6 = write_table(tmp_path / "acacia-rq6.tsv", columns, [
            {"instance": "excluded.ltl", "cap_s": 17, "result": "UNREALIZABLE"},
        ])
        peer = write_table(tmp_path / "peer.tsv", ("instance", "cap_s", "result"), [
            {"instance": "excluded.ltl", "cap_s": 600, "result": "REALIZABLE"},
        ])
        empty = write_table(tmp_path / "empty.tsv", ("instance", "result"), [])
        archived = write_table(tmp_path / "archived.csv", ("instance", "result", "seconds", "exit"), [
            {"instance": "excluded.ltl", "result": "REALIZABLE", "seconds": 0.1, "exit": 0},
        ], sep=",")
        out = tmp_path / "output"
        argv = [arg for name, value in {
            **paths, "acacia-corpus": corpus, "acacia-rq6": rq6, "ltlsynt-corpus": empty,
            "ltlsynt-rq6": empty, "semml-rq6": empty, "acacia-v1-rq6": peer,
            "corpus-map": mapping, "rq6-map": mapping, "corpus-tlsf-dir": tmp_path,
            "rq6-tlsf-dir": tmp_path, "archived-semml": empty, "archived-acacia-v1": archived,
            "out": out,
        }.items() for arg in (f"--{name}", str(value))]
        return argv, calls, out, corpus

    return setup


@pytest.mark.parametrize("custom", [False, True])
def test_effective_caps(setup_audit, custom):
    scope_calls = []
    argv, _, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("f-timeout", 60, "UNREALIZABLE"),
    ], scope_calls=scope_calls)
    if custom:
        synthesis, checker, ltlsynt = 301, 302, 550
        argv += ["--synthesis-timeout", str(synthesis), "--checker-timeout", str(checker),
                 "--ltlsynt-timeout", str(ltlsynt)]
    else:
        synthesis, checker, ltlsynt = 300, 300, 600

    assert audit.main(argv) == 0
    assert scope_calls == [("checker", "spot-atom-names", checker), ("acacia", "a-verified", synthesis),
                           ("checker", "a-verified", checker), ("ltlsynt", "f-timeout", ltlsynt)]
    for path in (out / "audit.tsv", out / "summary.tsv"):
        for row in read_table(path):
            assert row["synthesis_timeout_s"] == str(synthesis)
            assert row["checker_timeout_s"] == str(checker)
            assert row["ltlsynt_timeout_s"] == str(ltlsynt)


@pytest.mark.parametrize("legacy", [False, True])
def test_timeout_retried_with_larger_cap(setup_audit, legacy):
    argv, calls, out, _ = setup_audit([("f-timeout", 60, "UNREALIZABLE")])
    output = out / "audit.tsv"
    assert audit.main(argv) == 0
    previous, = read_table(output)
    assert previous["status"] == "unchecked"
    assert previous["reason"] == "ltlsynt timed out at 600 s"

    calls.clear()
    assert audit.main(argv) == 0
    assert not calls
    if legacy:
        write_table(output, audit.SPOT_COLUMNS, [previous])
    assert audit.main(argv + ["--ltlsynt-timeout", "900"]) == 0
    assert calls == [("ltlsynt", "f-timeout")]
    row, = read_table(output)
    assert row["status"] == "corroborated" and row["ltlsynt_timeout_s"] == "900"


@pytest.mark.parametrize("legacy", [False, True])
def test_confirmed_row_keeps_original_caps_on_reuse(setup_audit, legacy):
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("f-timeout", 60, "UNREALIZABLE"),
    ])
    output = out / "audit.tsv"
    assert audit.main(argv) == 0
    previous = read_table(output)
    assert previous[0]["status"] == "confirmed"
    if legacy:
        write_table(output, audit.SPOT_COLUMNS, previous)

    calls.clear()
    assert audit.main(argv + ["--synthesis-timeout", "450", "--checker-timeout", "500",
                             "--ltlsynt-timeout", "900"]) == 0
    assert calls == [("ltlsynt", "f-timeout")]
    confirmed, retried = read_table(output)
    assert confirmed == previous[0]
    assert retried["status"] == "corroborated" and retried["ltlsynt_timeout_s"] == "900"
    corpus, rq6 = read_table(out / "summary.tsv")
    assert corpus["synthesis_timeout_s"] == "300 | 450"
    assert corpus["checker_timeout_s"] == "300 | 500"
    assert corpus["ltlsynt_timeout_s"] == "600 | 900"
    assert rq6["ltlsynt_timeout_s"] == "900"


def test_only_unchecked_from_filters_and_verifies_tlsf(setup_audit, tmp_path, capsys):
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("b-unsupported", 17, "REALIZABLE"),
        ("f-timeout", 60, "UNREALIZABLE"), ("x-rejected", 17, "REALIZABLE"),
    ])
    assert audit.main(argv) == 0
    selection = out / "audit.tsv"
    rows = read_table(selection)
    # An unchecked entry from another set must not select the corpus instance.
    rows[-1]["set"] = "rq6"
    write_table(selection, audit.SPOT_COLUMNS, rows)
    (tmp_path / "b-unsupported.tlsf").write_text("// changed since the campaign\n")

    calls.clear()
    followup = tmp_path / "followup"
    assert audit.main(argv + ["--only-unchecked-from", str(selection), "--out", str(followup),
                             "--ltlsynt-timeout", "900"]) == 1
    assert calls == [("ltlsynt", "f-timeout")]
    changed_source, retried, missing_row = read_table(followup / "audit.tsv")
    assert changed_source["instance"] == "b-unsupported.ltl"
    assert changed_source["status"] == "unchecked"
    assert changed_source["reason"] == "TLSF SHA-256 disagrees with Acacia's recorded digest"
    assert retried["instance"] == "f-timeout.ltl" and retried["status"] == "corroborated"
    assert (missing_row["set"], missing_row["instance"], missing_row["status"], missing_row["method"]) == (
        "rq6", "x-rejected.ltl", "unchecked", "",
    )
    assert "MISSING rq6/x-rejected.ltl" in capsys.readouterr().err
    _, rq6, unchecked, missing = read_table(followup / "summary.tsv")
    assert rq6["missing"] == "1"
    assert unchecked["instance"] == changed_source["instance"] and not unchecked["missing"]
    assert (missing["set"], missing["instance"], missing["missing"]) == ("rq6", "x-rejected.ltl", "1")


def test_only_unchecked_from_carries_missing_keys_to_next_filter(setup_audit, tmp_path, capsys):
    argv, calls, out, campaign = setup_audit([
        ("e-mixed", 17, "UNREALIZABLE"), ("f-timeout", 60, "UNREALIZABLE"),
    ])
    assert audit.main(argv) == 0
    selection = out / "audit.tsv"
    assert [row["status"] for row in read_table(selection)] == ["unchecked", "unchecked"]

    remaining, absent = read_table(campaign)
    write_table(campaign, remaining, [remaining])
    write_table(tmp_path / "empty.tsv", ("instance", "result"), [
        {"instance": "e-mixed.ltl", "result": "UNREALIZABLE"},
    ])
    calls.clear()
    followup = tmp_path / "followup"
    assert audit.main(argv + ["--only-unchecked-from", str(selection), "--out", str(followup)]) == 1
    assert not calls
    missing_rows = read_table(followup / "audit.tsv")
    assert [(row["set"], row["instance"]) for row in missing_rows] == [
        ("corpus", "e-mixed.ltl"), ("corpus", "f-timeout.ltl"),
    ]
    for row in missing_rows:
        assert row["status"] == "unchecked" and not row["method"]
        assert row["reason"] == "not an exclusive candidate in this run"
    stderr = capsys.readouterr().err
    assert "MISSING corpus/e-mixed.ltl" in stderr
    assert "MISSING corpus/f-timeout.ltl" in stderr
    corpus, _, *missing = read_table(followup / "summary.tsv")
    assert corpus["missing"] == "2" and corpus["unchecked"] == "0"
    assert [(row["set"], row["instance"], row["missing"]) for row in missing] == [
        ("corpus", "e-mixed.ltl", "1"), ("corpus", "f-timeout.ltl", "1"),
    ]

    write_table(campaign, remaining, [remaining, absent])
    next_out = tmp_path / "next"
    assert audit.main(argv + ["--only-unchecked-from", str(followup / "audit.tsv"),
                             "--out", str(next_out), "--ltlsynt-timeout", "900"]) == 1
    assert calls == [("ltlsynt", "f-timeout")]
    recovered, still_missing = read_table(next_out / "audit.tsv")
    assert recovered["instance"] == "f-timeout.ltl" and recovered["status"] == "corroborated"
    assert still_missing["instance"] == "e-mixed.ltl" and still_missing["status"] == "unchecked"
    assert not still_missing["method"]
    assert still_missing["reason"] == "not an exclusive candidate in this run"
    assert "MISSING corpus/e-mixed.ltl" in capsys.readouterr().err


@pytest.mark.parametrize("report_name", ["audit.tsv", "summary.tsv"])
def test_only_unchecked_from_rejects_output_aliases(setup_audit, tmp_path, capsys, report_name):
    argv, calls, out, _ = setup_audit([("f-timeout", 60, "UNREALIZABLE")])
    assert audit.main(argv) == 0
    output = out / "audit.tsv"
    summary = out / "summary.tsv"
    report = out / report_name
    if report == summary:
        report.write_bytes(output.read_bytes())
    original = output.read_bytes(), summary.read_bytes()
    symlink = tmp_path / "symlink.tsv"
    symlink.symlink_to(report)
    hardlink = tmp_path / "hardlink.tsv"
    hardlink.hardlink_to(report)
    calls.clear()
    for selector in (report, symlink, hardlink):
        with pytest.raises(SystemExit, match="2"):
            audit.main(argv + ["--only-unchecked-from", str(selector)])
        assert f"aliases the output {report_name}" in capsys.readouterr().err
        assert (output.read_bytes(), summary.read_bytes()) == original
    assert not calls


def test_only_unchecked_from_rejects_outside_resume_keys(setup_audit, tmp_path, capsys):
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("f-timeout", 60, "UNREALIZABLE"),
    ])
    assert audit.main(argv) == 0
    output = out / "audit.tsv"
    summary = out / "summary.tsv"
    original = output.read_bytes(), summary.read_bytes()
    selector = tmp_path / "selector.tsv"
    selector.write_bytes(original[0])
    calls.clear()
    with pytest.raises(SystemExit, match="2"):
        audit.main(argv + ["--only-unchecked-from", str(selector)])
    assert "outside the selection: corpus/a-verified.ltl" in capsys.readouterr().err
    assert (output.read_bytes(), summary.read_bytes()) == original
    assert selector.read_bytes() == original[0]
    assert not calls


@pytest.mark.parametrize("status", ["confirmed", "corroborated"])
def test_shorter_control_timeout_preserves_matching_saved_evidence(setup_audit, monkeypatch, status):
    if status == "corroborated":
        monkeypatch.setenv("AUDIT_FAKE_CHECKER_SPOT", "2.17.0.dev")
    scope_calls = []
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("b-verified", 17, "REALIZABLE"),
        ("c-verified", 17, "REALIZABLE"), ("z-fresh", 17, "REALIZABLE"),
    ], scope_calls=scope_calls, control_min_cap=300)
    assert audit.main(argv) == 0
    output = out / "audit.tsv"
    first, second, mismatched, _ = read_table(output)
    assert first["status"] == second["status"] == status
    mismatched["checker_sha256"] = "0" * 64
    write_table(output, audit.COLUMNS, [first, second, mismatched])
    calls.clear()
    scope_calls.clear()

    assert audit.main(argv + ["--checker-timeout", "100"]) == 1
    assert not calls
    assert scope_calls == [("checker", "spot-atom-names", 100), ("checker", "spot-atom-names", 300)]
    reused_first, reused_second, mismatched, fresh = read_table(output)
    assert reused_first == first and reused_second == second
    for row in (mismatched, fresh):
        assert row["status"] == "unchecked" and not row["method"]
        assert not row["checker_atom_name_control"] and row["checker_timeout_s"] == "100"
        assert row["reason"] == "checker qualification failed: checker timed out at 100 s"


def test_interrupted_fallback_control_keeps_saved_evidence(setup_audit, monkeypatch):
    scope_calls = []
    argv, calls, out, _ = setup_audit([("a-verified", 17, "REALIZABLE")],
                                    scope_calls=scope_calls, control_min_cap=300)
    assert audit.main(argv) == 0
    output = out / "audit.tsv"
    summary = out / "summary.tsv"
    saved, = read_table(output)
    assert saved["status"] == "confirmed" and saved["checker_timeout_s"] == "300"
    original = output.read_bytes(), summary.read_bytes()
    scope = audit.run_systemd_scope

    def interrupt_fallback(command, cap, *args, **kwargs):
        if Path(command[1]).stem == "spot-atom-names" and cap == 300:
            assert (output.read_bytes(), summary.read_bytes()) == original
            raise SystemExit(130)
        return scope(command, cap, *args, **kwargs)

    calls.clear()
    scope_calls.clear()
    shorter = argv + ["--checker-timeout", "100"]
    with monkeypatch.context() as patch:
        patch.setattr(audit, "run_systemd_scope", interrupt_fallback)
        with pytest.raises(SystemExit, match="130"):
            audit.main(shorter)
    assert (output.read_bytes(), summary.read_bytes()) == original
    assert scope_calls == [("checker", "spot-atom-names", 100)]
    assert not calls

    scope_calls.clear()
    assert audit.main(shorter) == 0
    assert scope_calls == [("checker", "spot-atom-names", 100), ("checker", "spot-atom-names", 300)]
    assert not calls
    assert read_table(output) == [saved]


def test_interrupted_fallback_control_publishes_invalidated_row(setup_audit, tmp_path, monkeypatch):
    scope_calls = []
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("b-verified", 17, "REALIZABLE"),
    ], scope_calls=scope_calls, control_min_cap=300)
    assert audit.main(argv) == 0
    output = out / "audit.tsv"
    first, second = read_table(output)
    for saved in (first, second):
        assert saved["status"] == "confirmed" and saved["checker_timeout_s"] == "300"
    (tmp_path / "a-verified.tlsf").write_bytes(b"// changed campaign input\n")
    scope = audit.run_systemd_scope

    def interrupt_fallback(command, cap, *args, **kwargs):
        if Path(command[1]).stem == "spot-atom-names" and cap == 300:
            raise SystemExit(130)
        return scope(command, cap, *args, **kwargs)

    calls.clear()
    scope_calls.clear()
    shorter = argv + ["--checker-timeout", "100"]
    with monkeypatch.context() as patch:
        patch.setattr(audit, "run_systemd_scope", interrupt_fallback)
        with pytest.raises(SystemExit, match="130"):
            audit.main(shorter)
    assert scope_calls == [("checker", "spot-atom-names", 100)]
    assert not calls

    invalidated, preserved = read_table(output)
    assert invalidated["instance"] == first["instance"]
    assert invalidated["status"] == "unchecked" and not invalidated["method"]
    assert invalidated["reason"] == "TLSF SHA-256 disagrees with Acacia's recorded digest"
    assert preserved == second
    corpus, _, unchecked = read_table(out / "summary.tsv")
    assert (corpus["checked"], corpus["confirmed"], corpus["unchecked"]) == ("1", "1", "1")
    assert (unchecked["instance"], unchecked["reason"]) == (first["instance"], invalidated["reason"])

    scope_calls.clear()
    assert audit.main(shorter) == 1
    assert scope_calls == [("checker", "spot-atom-names", 100), ("checker", "spot-atom-names", 300)]
    assert not calls
    assert read_table(output) == [invalidated, second]


def test_unchecked_controller_retry_after_synthesizer_changes(setup_audit, tmp_path, monkeypatch):
    argv, calls, out, _ = setup_audit([("f-timeout", 60, "REALIZABLE")])
    assert audit.main(argv) == 0
    original, = read_table(out / "audit.tsv")
    assert original["status"] == "unchecked" and original["reason"] == "synthesis timed out at 300 s"
    calls.clear()
    assert audit.main(argv) == 0
    assert not calls

    with (tmp_path / "acacia").open("a") as binary:
        binary.write("\n")
    assert audit.main(argv) == 0
    assert calls == [("acacia", "f-timeout")]
    new_binary, = read_table(out / "audit.tsv")
    assert new_binary["acacia_sha256"] != original["acacia_sha256"]

    calls.clear()
    monkeypatch.setenv("AUDIT_FAKE_ACACIA_SPOT", "spot-copy")
    assert audit.main(argv) == 0
    assert calls == [("acacia", "f-timeout")]
    new_library, = read_table(out / "audit.tsv")
    assert new_library["acacia_spot_library"] != new_binary["acacia_spot_library"]
    assert new_library["acacia_spot_release"] == new_binary["acacia_spot_release"]

    calls.clear()
    (tmp_path / "spot-copy/pkgconfig/libspot.pc").write_text("Version: 2.17.2\n")
    assert audit.main(argv) == 0
    assert calls == [("acacia", "f-timeout")]
    new_release, = read_table(out / "audit.tsv")
    assert new_release["acacia_spot_library"] == new_library["acacia_spot_library"]
    assert new_release["acacia_spot_release"] != new_library["acacia_spot_release"]


@pytest.mark.parametrize("conflict", ["x-rejected", "x-spot-conflict"])
def test_classification_and_resume(setup_audit, tmp_path, monkeypatch, capsys, conflict):
    realizable = ["a-verified", "b-unsupported", "c-wrong-exit", "g-no-controller", "h-crash",
                  "i-synth-failed", "z-after-stop"]
    unrealizable = ["d-spot", "e-mixed", "f-timeout", "excluded"]
    opposite = conflict == "x-spot-conflict"
    (unrealizable if opposite else realizable).append(conflict)
    argv, calls, out, _ = setup_audit([
        ("a-verified", 120, "UNREALIZABLE"),
        *((name, 17, "REALIZABLE") for name in realizable),
        *((name, 60, "UNREALIZABLE") for name in unrealizable),
    ])
    scope = audit.run_systemd_scope

    def interrupt_once(command, *args, **kwargs):
        if Path(command[0]).name == "checker" and Path(command[1]).stem == "b-unsupported":
            monkeypatch.setattr(audit, "run_systemd_scope", scope)
            raise SystemExit(130)
        return scope(command, *args, **kwargs)

    monkeypatch.setattr(audit, "run_systemd_scope", interrupt_once)
    with pytest.raises(SystemExit, match="130"):
        audit.main(argv)
    rows = {row["instance"]: row for row in read_table(out / "audit.tsv")}
    assert len(rows) == 11
    assert rows["a-verified.ltl"]["status"] == "confirmed"
    interrupted = {row["instance"]: row["reason"] for row in read_table(out / "summary.tsv")
                   if row["instance"]}
    assert interrupted == {
        instance: "audit interrupted before check completed" for instance in rows
        if instance != "a-verified.ltl"
    }
    for instance, reason in interrupted.items():
        assert rows[instance]["reason"] == reason
        assert rows[instance]["status"] == "unchecked" and not rows[instance]["method"]

    assert audit.main(argv) == int(opposite)
    assert calls.count(("checker", "a-verified")) == 1
    assert all(instance != "excluded" for _, instance in calls)
    assert (("checker", "z-after-stop") in calls) == (not opposite)
    assert ("CONTRADICTED" in capsys.readouterr().err) == opposite

    rows = {row["instance"]: row for row in read_table(out / "audit.tsv")}
    assert {name: row["status"] for name, row in rows.items()} == {
        "a-verified.ltl": "confirmed", "b-unsupported.ltl": "unchecked",
        "c-wrong-exit.ltl": "unchecked", "d-spot.ltl": "corroborated", "e-mixed.ltl": "unchecked",
        "f-timeout.ltl": "unchecked", "g-no-controller.ltl": "unchecked", "h-crash.ltl": "unchecked",
        "i-synth-failed.ltl": "unchecked", f"{conflict}.ltl": "contradicted" if opposite else "unchecked",
        "z-after-stop.ltl": "unchecked" if opposite else "confirmed",
    }
    for row in rows.values():
        source = (tmp_path / row["instance"]).with_suffix(".tlsf")
        assert row["tlsf_sha256"] == hashlib.sha256(source.read_bytes()).hexdigest()
        if row["acacia_verdict"] == "REALIZABLE":
            assert row["checker_sha256"] == hashlib.sha256((tmp_path / "checker").read_bytes()).hexdigest()
            assert row["checker_version"] == audit.CHECK_METHOD_VERSION
            assert row["checker_atom_name_control"] == "passed"
        else:
            assert not row["checker_atom_name_control"]
        for name, release in (("acacia", "2.17.0.dev"), ("ltlsynt", "2.17.0.dev"), ("checker", "2.17.2")):
            assert row[f"{name}_spot_release"] == release
            assert row[f"{name}_spot_library"] == str(tmp_path / release / "libspot.so.0.0.0")
        for name in ("acacia", "ltlsynt"):
            assert row[f"{name}_sha256"] == hashlib.sha256((tmp_path / name).read_bytes()).hexdigest()
    assert rows["a-verified.ltl"]["cap_s"] == "17"
    assert rows["b-unsupported.ltl"]["reason"].startswith("verify_unsupported")
    assert rows["e-mixed.ltl"]["tlsf_status"] == "unrealizable"
    assert "did not give a usable verdict" in rows["e-mixed.ltl"]["reason"]
    assert "timed out" in rows["f-timeout.ltl"]["reason"]
    assert "did not write a controller" in rows["g-no-controller.ltl"]["reason"]
    assert "controller checker failed (exit -9 (verified))" == rows["h-crash.ltl"]["reason"]
    assert "synthesis did not succeed" in rows["i-synth-failed.ltl"]["reason"]
    assert all(("checker", name) not in calls for name in ("g-no-controller", "i-synth-failed"))
    if opposite:
        assert "audit stopped" in rows["z-after-stop.ltl"]["reason"]
    else:
        assert rows["x-rejected.ltl"]["reason"].startswith("failed_verification")
    corpus, rq6, *unchecked = read_table(out / "summary.tsv")
    assert [corpus[field] for field in ("checked", "confirmed", "corroborated", "contradicted", "unchecked")] == [
        "3", "1" if opposite else "2", "1", str(int(opposite)), "8",
    ]
    assert rq6["set"] == "rq6" and rq6["checked"] == "0"
    assert {row["instance"]: row["reason"] for row in unchecked} == {
        instance: row["reason"] for instance, row in rows.items() if row["status"] == "unchecked"
    }
    assert all(corpus[field] == rows["a-verified.ltl"][field] for field in audit.SPOT_FIELDS)
    previous_calls = calls.copy()
    assert audit.main(argv) == int(opposite)
    assert calls == previous_calls


@pytest.mark.parametrize(("identity", "change"), [
    ("manifest", "fresh"), ("row", "fresh"), ("manifest", "replaced"), ("manifest", "missing"),
])
def test_wrong_campaign_source(setup_audit, tmp_path, identity, change):
    argv, calls, out, _ = setup_audit([("a-verified", 17, "REALIZABLE")], identity=identity)
    source = tmp_path / "a-verified.tlsf"
    if change != "fresh":
        assert audit.main(argv) == 0
        assert read_table(out / "audit.tsv")[0]["status"] == "confirmed"
        calls.clear()
    if change == "missing":
        source.unlink()
        reason = "cannot hash"
        digest = ""
    else:
        source.write_bytes(b"// different specification with the same filename\n")
        reason = "TLSF SHA-256 disagrees"
        digest = hashlib.sha256(source.read_bytes()).hexdigest()

    assert audit.main(argv) == 1
    row, = read_table(out / "audit.tsv")
    assert row["status"] == "unchecked" and reason in row["reason"]
    assert row["tlsf_sha256"] == digest
    assert not calls
    assert read_table(out / "summary.tsv")[0]["checked"] == "0"


@pytest.mark.parametrize("change", ["cap", "verdict", "digest", "legacy", "empty-digest"])
def test_resume_identity(setup_audit, tmp_path, change):
    argv, calls, out, corpus = setup_audit([("e-mixed", 60, "REALIZABLE")], identity="row")
    output = out / "audit.tsv"
    assert audit.main(argv) == 0
    original, = read_table(output)
    assert original["status"] == "confirmed"
    calls.clear()

    campaign, = read_table(corpus)
    campaign["cap_s"] = "17"
    if change == "verdict":
        campaign["result"] = "UNREALIZABLE"
    elif change == "digest":
        source = tmp_path / campaign["tlsf_file"]
        source.write_bytes(b"// changed campaign input\n")
        campaign["tlsf_sha256"] = hashlib.sha256(source.read_bytes()).hexdigest()
    elif change == "legacy":
        write_table(output, [key for key in audit.UNQUALIFIED_COLUMNS if key != "tlsf_sha256"],
                    [original])
    elif change == "empty-digest":
        write_table(output, original, [{**original, "tlsf_sha256": ""}])
    write_table(corpus, campaign, [campaign])
    with (tmp_path / "acacia").open("a") as binary:
        binary.write("\n")

    assert audit.main(argv) == 0
    row, = read_table(output)
    assert row["cap_s"] == "17"
    assert row["acacia_verdict"] == campaign["result"]
    assert row["tlsf_sha256"] == campaign["tlsf_sha256"]
    if change == "cap":
        assert not calls
        assert row == {**original, "cap_s": "17"}
    elif change == "verdict":
        assert calls == [("ltlsynt", "e-mixed")]
        assert row["status"] == "unchecked"
    else:
        assert calls == [("acacia", "e-mixed"), ("checker", "e-mixed")]
        assert row["status"] == "confirmed"
        assert row["acacia_sha256"] != original["acacia_sha256"]


@pytest.mark.parametrize("change", ["unqualified", "binary", "method", "control"])
def test_resume_requires_qualified_checker(setup_audit, tmp_path, change):
    argv, calls, out, _ = setup_audit([("x-rejected", 17, "REALIZABLE")])
    output = out / "audit.tsv"
    assert audit.main(argv) == 0
    saved, = read_table(output)
    assert saved["status"] == "unchecked"
    calls.clear()

    # Simulate the old checker claiming success for the same TLSF and verdict.
    saved.update(status="confirmed", reason="verified")
    if change == "unqualified":
        saved["checker_version"] = "no --version option"
    elif change == "binary":
        with (tmp_path / "checker").open("a") as binary:
            binary.write("\n")
    elif change == "method":
        saved["checker_version"] = "audit-check-v0"
    else:
        saved["checker_atom_name_control"] = ""
    write_table(output, audit.UNQUALIFIED_COLUMNS if change == "unqualified" else saved, [saved])

    assert audit.main(argv) == 0
    row, = read_table(output)
    assert row["tlsf_sha256"] == saved["tlsf_sha256"]
    assert row["status"] == "unchecked"
    assert row["reason"].startswith("failed_verification")
    assert calls == [("acacia", "x-rejected"), ("checker", "x-rejected")]


@pytest.mark.parametrize("failure", ["legacy", "bad-control", "missing-checker"])
def test_failed_qualification_replaces_stale_reports(setup_audit, tmp_path, monkeypatch, failure):
    argv, calls, out, _ = setup_audit([
        ("a-verified", 17, "REALIZABLE"), ("d-spot", 17, "UNREALIZABLE"),
    ])
    assert audit.main(argv) == 0
    assert read_table(out / "audit.tsv")[0]["status"] == "confirmed"
    calls.clear()
    if failure == "legacy":
        rows = read_table(out / "audit.tsv")
        rows[1]["status"] = "confirmed"
        write_table(out / "audit.tsv", audit.QUALIFIED_COLUMNS, rows)
    if failure == "missing-checker":
        (tmp_path / "checker").unlink()
        reason = "cannot hash"
    else:
        monkeypatch.setenv("AUDIT_FAKE_BAD_CHECKER", "1")
        reason = "checker failed the atom-name negative control"

    assert audit.main(argv) == 1
    controller, ltlsynt = read_table(out / "audit.tsv")
    assert controller["status"] == "unchecked" and not controller["method"]
    assert reason in controller["reason"]
    assert ltlsynt["status"] == "corroborated"
    assert ltlsynt["checker_spot_library"] == controller["checker_spot_library"]
    corpus, _, incomplete = read_table(out / "summary.tsv")
    assert corpus["confirmed"] == "0" and corpus["corroborated"] == "1"
    assert incomplete["instance"] == "a-verified.ltl" and incomplete["reason"] == controller["reason"]
    assert calls == ([("ltlsynt", "d-spot")] if failure == "legacy" else [])


@pytest.mark.parametrize(("directory", "release"), [
    ("2.17.0.dev", "2.17.0.dev"), ("spot-copy", "2.17.0.dev"), ("unknown", "unavailable"),
])
def test_controller_corroboration_without_distinct_spot_releases(setup_audit, monkeypatch, directory, release):
    argv, calls, out, _ = setup_audit([("a-verified", 17, "REALIZABLE")])
    assert audit.main(argv) == 0
    assert read_table(out / "audit.tsv")[0]["status"] == "confirmed"
    calls.clear()
    monkeypatch.setenv("AUDIT_FAKE_CHECKER_SPOT", directory)
    assert audit.main(argv) == 0
    row, = read_table(out / "audit.tsv")
    assert row["status"] == "corroborated"
    assert row["checker_spot_release"] == release
    assert calls == [("acacia", "a-verified"), ("checker", "a-verified")]


def test_ltlsynt_version_fallback_without_checker(setup_audit, tmp_path, monkeypatch):
    argv, calls, out, _ = setup_audit([("d-spot", 17, "UNREALIZABLE")])
    (tmp_path / "checker").unlink()
    monkeypatch.setenv("AUDIT_FAKE_LTLSYNT_NO_LINKAGE", "1")
    assert audit.main(argv) == 0
    row, = read_table(out / "audit.tsv")
    assert row["status"] == "corroborated"
    assert row["checker_spot_library"] == "unavailable"
    assert row["ltlsynt_spot_library"] == "unavailable"
    assert row["ltlsynt_spot_release"] == "2.17.0.dev"
    assert calls == [("ltlsynt", "d-spot")]


def test_missing_campaign_digest(setup_audit):
    argv, calls, out, _ = setup_audit([("a-verified", 17, "REALIZABLE")], identity="absent")
    assert audit.main(argv) == 1
    row, = read_table(out / "audit.tsv")
    assert row["status"] == "unchecked"
    assert row["reason"] == "campaign TLSF SHA-256 unavailable"
    assert row["tlsf_sha256"] and not calls
