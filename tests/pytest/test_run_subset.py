import importlib.util
import pathlib
import subprocess
import sys
from types import SimpleNamespace

import pytest


ROOT = pathlib.Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "benchmarking" / "run-syntcomp26-coverage.py"


def load_module():
    sys.path.insert(0, str(SCRIPT.parent))
    try:
        spec = importlib.util.spec_from_file_location("run_subset", SCRIPT)
        module = importlib.util.module_from_spec(spec)
        assert spec.loader is not None
        spec.loader.exec_module(module)
        return module
    finally:
        sys.path.pop(0)


def test_read_instance_list_ignores_comments_and_blank_lines(tmp_path):
    manifest = tmp_path / "panel.list"
    manifest.write_text(
        "# generated manifest\n\nfirst.ltl\n  # indented comment\n second.ltl \n"
    )

    assert load_module().subset_read_instance_list(manifest) == ["first.ltl", "second.ltl"]


def test_default_source_map_is_derived_from_repository():
    module = load_module()

    assert module.subset_DEFAULT_SOURCE_MAP == (
        ROOT / "tests/suites/benchmarks/syntcomp24/sources.tsv"
    )


def test_read_tlsf_map_accepts_headered_input(tmp_path):
    tlsf_map = tmp_path / "tlsf-sources.tsv"
    tlsf_map.write_text("instance\ttlsf\nAlarm.ltl\tAlarm.tlsf\n")

    assert load_module().subset_read_tlsf_map(tlsf_map) == {"Alarm.ltl": "Alarm.tlsf"}


def test_read_tlsf_map_accepts_headerless_input(tmp_path):
    tlsf_map = tmp_path / "ad-hoc.tsv"
    tlsf_map.write_text("Alarm.ltl\tAlarm.tlsf\n")

    assert load_module().subset_read_tlsf_map(tlsf_map) == {"Alarm.ltl": "Alarm.tlsf"}


def test_read_tlsf_map_keeps_paths_relative_without_corpus(tmp_path):
    tlsf_map = tmp_path / "ad-hoc.tsv"
    tlsf_map.write_text("Alarm.ltl\tnested/Alarm.tlsf\n")

    assert load_module().subset_read_tlsf_map(tlsf_map)["Alarm.ltl"] == "nested/Alarm.tlsf"


def test_read_tlsf_map_resolves_paths_from_corpus(tmp_path):
    tlsf_map = tmp_path / "tlsf-sources.tsv"
    tlsf_map.write_text("instance\ttlsf\nAlarm.ltl\tnested/Alarm.tlsf\n")
    corpus = tmp_path / "corpus"

    assert load_module().subset_read_tlsf_map(tlsf_map, corpus)["Alarm.ltl"] == str(
        corpus / "nested/Alarm.tlsf"
    )


def test_parse_tlsf_semantics_is_order_insensitive():
    parse = load_module().subset__parse_tlsf_semantics

    assert parse("Strict,Mealy") == ("Mealy", True)
    assert parse("Moore, Strict") == ("Moore", True)
    assert parse(" Mealy ") == ("Mealy", False)
    assert parse("Strict") is None
    assert parse("Mealy,Moore") is None
    assert parse("Mealy,Weak") is None


def test_preconverted_ltlsynt_uses_frozen_semantics_map(monkeypatch, tmp_path):
    module = load_module()
    (tmp_path / "all.list").write_text("a.ltl\n")
    pairs = tmp_path / "pairs"
    pairs.mkdir()
    (pairs / "a.ltl").write_text("G(i -> o)\n")
    (pairs / "a.part").write_text(".inputs: i\n.outputs: o\n")
    (tmp_path / "failures.list").write_text("")
    semantics = tmp_path / "semantics.tsv"
    semantics.write_text("instance\tsemantics\na.ltl\tMoore\n")
    assert module.subset_read_semantics_map(semantics) == {"a.ltl": "Moore"}
    commands = []

    def fake_run(cmd, _timeout):
        commands.append(cmd)
        return SimpleNamespace(stdout="REALIZABLE\n", stderr="", returncode=0,
                               seconds=0.1, timed_out=False, resource_limited=False)

    monkeypatch.setattr(module, "run_process_group", fake_run)
    monkeypatch.setattr(sys, "argv", [str(SCRIPT), "--tool", "ltlsynt", "--bin", "fake",
                                      "--list", str(tmp_path / "all.list"),
                                      "--instances-dir", str(pairs),
                                      "--syfco-failures", str(tmp_path / "failures.list"),
                                      "--semantics-map", str(semantics)])
    module.subset_main()
    assert "--semantics=Moore" in commands[0]


@pytest.mark.parametrize("machine_model", ["Mealy", "Moore"])
@pytest.mark.parametrize("is_strict", [False, True])
def test_convert_tlsf_preserves_source_semantics_and_refreshes_strict_cache(
    tmp_path, machine_model, is_strict,
):
    module = load_module()
    tlsf = tmp_path / "example.tlsf"
    tlsf.write_text("INFO {}\n")
    output_dir = tmp_path / "converted"
    output_dir.mkdir()
    if is_strict:
        (output_dir / "example.ltl").write_text("old non-strict formula\n")
        (output_dir / "example.part").write_text(".inputs: i\n.outputs: o\n")
    semantics = f"Strict,{machine_model}" if is_strict else machine_model
    log = tmp_path / "syfco.log"
    syfco = tmp_path / "syfco"
    syfco.write_text(
        "#!/usr/bin/env python3\n"
        "import pathlib\n"
        "import sys\n"
        f"log = pathlib.Path({str(log)!r})\n"
        "with log.open('a') as stream:\n"
        "    stream.write(' '.join(sys.argv[1:]) + '\\n')\n"
        "if sys.argv[1] == '--print-semantics':\n"
        f"    print({semantics!r})\n"
        "else:\n"
        "    part = pathlib.Path(sys.argv[sys.argv.index('--part-file') + 1])\n"
        "    part.write_text('.inputs: i\\n.outputs: o\\n')\n"
        "    if '--overwrite-semantics' in sys.argv:\n"
        f"        assert sys.argv[sys.argv.index('--overwrite-semantics') + 1] == {machine_model!r}\n"
        "        assert '-pxo' in sys.argv\n"
        "        print('(o U !i) || G o')\n"
        "    else:\n"
        "        print('G(i -> o)')\n"
    )
    syfco.chmod(0o755)

    expected = (output_dir / "example.ltl", machine_model)
    assert module.subset_convert_tlsf(str(syfco), tlsf, output_dir) == expected
    assert module.subset_convert_tlsf(str(syfco), tlsf, output_dir) == expected

    calls = log.read_text().splitlines()
    flags = f"--overwrite-semantics {machine_model} -pxo " if is_strict else ""
    conversion = ("--format ltlxba --mode fully " + flags +
                  f"--part-file {output_dir / 'example.part'} {tlsf}")
    assert calls == [
        f"--print-semantics {tlsf}",
        conversion,
        f"--print-semantics {tlsf}",
    ] + ([conversion] if is_strict else [])
    assert expected[0].read_text() == (
        "(o U !i) || G o\n" if is_strict else "G(i -> o)\n"
    )


def test_resource_limit_is_not_reported_as_unknown():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=True,
        stdout="UNKNOWN\n",
        stderr="",
        returncode=3,
    )

    assert module.classify_run(run) == "RESOURCE_LIMIT"


def test_failed_run_is_not_accepted_as_a_printed_verdict():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="REALIZABLE\n",
        stderr="solver failed after printing",
        returncode=3,
    )

    assert module.classify_run(run) == "ERROR"


def test_unknown_requires_the_documented_exit_code():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="UNKNOWN\n",
        stderr="",
        returncode=2,
    )

    assert module.classify_run(run) == "UNKNOWN"


def test_acacia1x_accepts_unrealizable_at_exit_one():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="UNREALIZABLE\n",
        stderr="",
        returncode=1,
    )

    assert module.classify_run(run, "acacia1x") == "UNREALIZABLE"


def test_acacia1x_rejects_unrealizable_at_exit_zero():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="UNREALIZABLE\n",
        stderr="",
        returncode=0,
    )

    assert module.classify_run(run, "acacia1x") == "ERROR"


def test_acacia1x_accepts_unknown_at_exit_three():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="UNKNOWN\n",
        stderr="",
        returncode=3,
    )

    assert module.classify_run(run, "acacia1x") == "UNKNOWN"


def test_acacia1x_rejects_unknown_at_exit_two():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="UNKNOWN\n",
        stderr="",
        returncode=2,
    )

    assert module.classify_run(run, "acacia1x") == "ERROR"


def test_acacia1x_rejects_nonzero_exit_with_verdict():
    module = load_module()
    run = SimpleNamespace(
        timed_out=False,
        resource_limited=False,
        stdout="REALIZABLE\n",
        stderr="",
        returncode=3,
    )

    assert module.classify_run(run, "acacia1x") == "ERROR"


def test_acacia1x_rejects_tlsf_map():
    result = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "subset",
            "--bin",
            "acacia-v1",
            "--tool",
            "acacia1x",
            "--tlsf-map",
            "unused.tsv",
        ],
        capture_output=True,
        text=True,
    )

    assert result.returncode == 2
    assert (
        "Acacia v1 predates the TLSF frontend and must be fed converted "
        ".ltl/.part pairs"
    ) in result.stderr


def test_raw_provenance_sidecar_and_expanded_resume_preserve_master_contract(
        tmp_path, master_benchmark_reader):
    module = load_module()
    master = master_benchmark_reader("run-syntcomp26-coverage.py")
    binary = tmp_path / "solver"
    binary.write_text("fake binary")
    output = tmp_path / "raw.tsv"
    options = dict(label="candidate", tool="acacia", binary=binary, revision="frozen",
                   flags="", cap=17, memory_max="8G", memory_swap_max="0")
    raw = module.subset_RawObservations(output, resume=False, **options)
    from benchlib import RunResult
    raw.record_run("case.ltl", "case.tlsf", RunResult(
        "REALIZABLE\n", "", 0, 0.1, False, scope_unit="acacia-test.scope",
        memory_peak_bytes=4096, scope_memory_peak_source="cgroup-v2/memory.peak",
        scope_memory_peak_missing_reason="", memory_cgroup="/invocation"))
    assert master.load_output(output)[0]["scope_memory_peak_bytes"] == "4096"
    restored = raw.coverage.load_output(output)
    assert restored[0]["memory_cgroup"] == "/invocation"
    raw.coverage.atomic_write_tsv(output, raw.coverage.OUTPUT_COLUMNS + raw.coverage.MEMORY_COLUMNS,
                                  restored)
    output.with_name(output.name + ".memory.tsv").unlink()
    original = output.read_bytes()
    resumed = module.subset_RawObservations(output, resume=True, **options)
    assert output.with_name("raw-legacy.tsv").read_bytes() == original
    assert resumed.rows == restored
    resumed.record_syfco_failure("failed.ltl", "failed.tlsf")
    assert [row["result"] for row in master.load_output(output)] == ["REALIZABLE", "SYFCO-FAIL"]
    assert resumed.coverage.load_output(output)[1]["scope_memory_peak_missing_reason"] == (
        "not executed: SyFCo conversion failed")


@pytest.mark.parametrize("name,resume", [
    ("acacia1x-T", False), ("v1", False), ("ltlsynt-T", False), ("ltlsynt-T", True),
])
def test_subset_refuses_cav_fronts_and_v1_identity(monkeypatch, tmp_path, name, resume, capsys):
    module = load_module()
    binary = tmp_path / name
    binary.write_text("#!/bin/sh\necho REALIZABLE >&2\n")
    binary.chmod(0o755)
    options = ["--bin", str(binary)]
    if name == "v1":
        monkeypatch.setattr(module, "FROZEN_ACACIA1X_SHA256", module.sha256_file(binary))
        options = ["--bin", "/bin/true", "--binary-identity", str(binary)]
    listing, mapping, output = (tmp_path / name for name in ("list", "map", "raw.tsv"))
    listing.write_text("case.ltl\n")
    mapping.write_text("instance\ttlsf\ncase.ltl\tcase.tlsf\n")
    (tmp_path / "case.tlsf").write_text("INFO {}\n")
    monkeypatch.setattr(sys, "argv", [
        "subset", *options, "--list", str(listing), "--tlsf-map", str(mapping),
        "--tlsf-corpus", str(tmp_path), "--systemd-scope", "--timeout", "1",
        "--raw-tsv", str(output), "--solver-label", "candidate", *(["--resume"] if resume else []),
    ])
    monkeypatch.setattr(module, "run_systemd_scope", lambda *a, **kw: pytest.fail("unexpected launch"))
    with pytest.raises(SystemExit) as error:
        module.subset_main()
    assert error.value.code == 2
    assert "require the TLSF coverage runner" in capsys.readouterr().err
