import csv
from hashlib import sha256
import json
from pathlib import Path
import shlex

import pytest


@pytest.fixture
def rq5(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "benchmarking/cav"))
    import rq5

    return rq5


def write_tsv(path, fields, rows):
    with path.open("w", newline="") as stream:
        writer = csv.writer(stream, delimiter="\t")
        writer.writerow(fields.split())
        writer.writerows(rows)


def read_tsv(path):
    with path.open(newline="") as stream:
        return list(csv.DictReader(stream, delimiter="\t"))


def digest(instance):
    return sha256(("rq5-20261215:" + instance).encode()).hexdigest()


def test_panel_selects_by_hash_after_forced_and_skips_duplicates(rq5, tmp_path):
    phases = tmp_path / "phases"

    def winner(instance, kind, **metadata):
        directory = phases / "headline" / "17" / f"{instance}-0"
        directory.mkdir(parents=True)
        events = [
            dict(event="worker_spec", worker=1, worker_pid=100, kind="both:parity:spot"),
            dict(event="worker_spec", worker=2, worker_pid=101, kind=kind, **metadata),
            dict(event="parent_winner", worker=2, worker_pid=101, exit_code=0),
        ]
        (directory / "99-final.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        return ["headline", instance, 17, "REALIZABLE", 0, 0]

    native = sorted((f"native-{i}.ltl" for i in range(23)), key=digest)
    rows = [winner(instance, "legacy", requested_backend="backward") for instance in native]
    other_winners = [
        ("sparse.ltl", "unreal:formula:spot-guarded-sparse", "native"),
        ("parity.ltl", "both:parity:oxidd", "parity-oxidd"),
        ("lift.ltl", "both:gr1-real-lift:oxidd", "gr1-lift"),
        ("spot.ltl", "both:parity:spot", "spot"),
        ("obligation.ltl", "both:obligation:spot", "spot"),
        ("symcount.ltl", "both:symcount:spot", "symcount"),
    ]
    rows += [winner(instance, arm) for instance, arm, _ in other_winners]
    rows += [
        rows[1],  # this duplicate must not fill a sample slot
        ["headline", "undecided.ltl", 17, "TIMEOUT", 124, 0],
        ["headline", "later.ltl", 120, "UNREALIZABLE", 1, 0],
    ]
    forced = tmp_path / "forced.tsv"
    forced.write_text(f"{native[0]}\tDPA budget example\n"
                      "outside.ltl\tarchive allocation loss\n"
                      f"{native[0]}\tduplicate\n"
                      "sparse.ltl\tarchive DPA limit loss\n")
    headline = tmp_path / "headline.tsv"
    output = tmp_path / "panel.tsv"
    fields = "solver_label instance cap_s result exit_code run_index"
    argv = ["panel", str(headline), "--phase-records-dir", str(phases), "--forced", str(forced),
            "--output", str(output)]
    write_tsv(headline, fields, rows)
    rq5.cli(argv)
    first = output.read_bytes()
    write_tsv(headline, fields, reversed(rows))
    rq5.cli(argv)
    assert output.read_bytes() == first

    panel = read_tsv(output)
    assert [(row["instance"], row["stratum"], row["reason"]) for row in panel[:3]] == [
        (native[0], "native", "DPA budget example"),
        ("outside.ltl", "", "archive allocation loss"),
        ("sparse.ltl", "native", "archive DPA limit loss"),
    ]
    assert [row["instance"] for row in panel[3:] if row["stratum"] == "native"] == native[1:21]
    assert {row["instance"]: row["stratum"] for row in panel} == {
        **dict.fromkeys(native[:21], "native"),
        **{instance: stratum for instance, _, stratum in other_winners},
        "outside.ltl": "",
        "undecided.ltl": "undecided",
    }
    assert len(panel) == len({row["instance"] for row in panel})
    assert all(row["selection_hash"] == digest(row["instance"]) for row in panel)


def test_plan_shuffles_each_instance_and_reads_preset_arms(rq5, tmp_path, monkeypatch):
    preset = "fixture"
    arms = ["test:future:alpha", "test:future:beta", "test:new:gamma"]
    config = tmp_path / "acacia-presets.json"
    config.write_text(json.dumps({"presets": {preset: {"default_arms": ",".join(arms)}}}))
    monkeypatch.setattr(rq5, "PRESETS", config)
    panel = tmp_path / "panel.tsv"
    instances = ["z.ltl", "a.ltl"]
    write_tsv(panel, "instance stratum reason selection_hash",
              [(instance, "native", "sampled", digest(instance)) for instance in instances])
    output = tmp_path / "plan.tsv"
    phases = tmp_path / "phase records"
    argv = ["plan", str(panel), "--preset", preset, "--seed", "215",
            "--phase-records-dir", str(phases), "--output", str(output)]
    rq5.cli(argv)
    first = output.read_bytes()
    rq5.cli(argv)
    assert output.read_bytes() == first

    instrumented, plain = "full-instrumented", "full-plain"
    alpha, beta, gamma = (f"alone-{arm}" for arm in arms)
    rows = read_tsv(output)
    assert [row["instance"] for row in rows] == (["z.ltl"] * 5 + ["a.ltl"] * 5) * 3
    assert [row["repetition"] for row in rows] == ["1"] * 10 + ["2"] * 10 + ["3"] * 10
    assert [row["order_index"] for row in rows] == [str(i) for i in range(1, 11)] * 3
    assert [row["treatment"] for row in rows] == [
        instrumented, beta, alpha, gamma, plain,
        alpha, gamma, plain, instrumented, beta,
        gamma, beta, instrumented, plain, alpha,
        alpha, beta, gamma, instrumented, plain,
        gamma, beta, instrumented, plain, alpha,
        gamma, beta, instrumented, plain, alpha,
    ]
    for row in rows:
        flags = shlex.split(row["runner_flags"])
        assert flags[:4] == ["--caps", "17", "--preset", preset]
        treatment = row["treatment"]
        if treatment == instrumented:
            assert flags[4:] == ["--collect-rusage", "--phase-records-dir",
                                 str(phases / row["repetition"])]
        elif treatment == plain:
            assert flags[4:] == ["--no-collect-rusage"]
        else:
            assert flags[4:6] == ["--no-collect-rusage", "--flags"]
            assert shlex.split(flags[6]) == ["--arms", treatment.removeprefix("alone-")]


def test_followup_uses_any_full_decision_at_17_seconds(rq5, tmp_path):
    panel = tmp_path / "panel.tsv"
    write_tsv(panel, "instance", [(i,) for i in ("instrumented", "plain", "alone", "later")])
    results = tmp_path / "results.tsv"
    write_tsv(results, "instance cap_s solver_label result repetition", [
        ("instrumented", 17, "full-plain", "TIMEOUT", 1),
        ("instrumented", 17, "full-instrumented", "REALIZABLE", 1),
        ("plain", 17, "full-plain", "UNREALIZABLE", 1),
        ("alone", 17, "alone-some-arm", "REALIZABLE", 1),
        ("later", 120, "full-plain", "REALIZABLE", 1),
    ] + [
        (instance, 17, treatment, result, repetition)
        for instance in ("alone", "later")
        for repetition in (1, 2, 3)
        for treatment, result in (("full-instrumented", "MEMOUT"), ("full-plain", "TIMEOUT"))
    ])
    output = tmp_path / "plan.tsv"
    preset = "otf_sparse_formula_parity"
    rq5.cli(["plan", str(panel), "--preset", preset, "--seed", "215",
             "--after", str(results), "--output", str(output)])

    assert {row["instance"] for row in read_tsv(output)} == {
        "instrumented", "plain", "alone", "later",
    }
    rows = read_tsv(tmp_path / "plan-120.tsv")
    assert [(row["repetition"], row["order_index"], row["instance"]) for row in rows] == [
        (str(repetition), str(order), instance)
        for repetition in range(1, 4)
        for order, instance in enumerate(("alone", "later"), 1)
    ]
    assert {row["treatment"] for row in rows} == {"full-plain"}
    assert {row["runner_flags"] for row in rows} == {
        f"--caps 120 --preset {preset} --no-collect-rusage",
    }


@pytest.mark.parametrize("fields, rows", [
    ("instance cap_s treatment result repetition", []),
    ("instance cap_s treatment result repetition", [
        ("incomplete", 17, "full-instrumented", "TIMEOUT", repetition)
        for repetition in (1, 2, 2)
    ] + [
        ("incomplete", 17, "full-plain", "TIMEOUT", repetition)
        for repetition in (1, 2, 3)
    ]),
    ("instance treatment result repetition", [("incomplete", "full-plain", "REALIZABLE", 1)]),
], ids=["empty", "duplicate-repetition", "missing-cap"])
def test_followup_rejects_incomplete_17_second_results(rq5, tmp_path, capsys, fields, rows):
    panel = tmp_path / "panel.tsv"
    write_tsv(panel, "instance", [("incomplete",)])
    results = tmp_path / "results.tsv"
    write_tsv(results, fields, rows)

    with pytest.raises(SystemExit) as error:
        rq5.cli(["plan", str(panel), "--preset", "otf_sparse_formula_parity", "--seed", "215",
                 "--after", str(results), "--output", str(tmp_path / "plan.tsv")])
    assert error.value.code == 2
    message = capsys.readouterr().err
    assert "incomplete is missing 17 s observations" in message
    assert "full-instrumented repetition 3" in message
    assert not (tmp_path / "plan-120.tsv").exists()
