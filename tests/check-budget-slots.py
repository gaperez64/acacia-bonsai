#!/usr/bin/env python3
"""Check the shipping decision race's budget pin and worker accounting."""

from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time


HELPER = "both:obligation:spot"
SPOT = "both:parity:spot"
OXIDD = "both:parity:oxidd"
LIFT = "both:gr1-real-lift:oxidd"
COUNT = "both:symcount:spot"


def identity(row):
    if row["kind"] != "legacy":
        return row["kind"]
    polarity = row["requested_polarity"].lower()
    transform = row["translation"] if polarity == "real" else row["transform"]
    return f"{polarity}:{transform}:{row['requested_backend']}:{row['provider']}"


def native_limit():
    # Native GR(1) uses the real cgroup even when the supervisor sees a simulated cap.
    membership = Path("/proc/self/cgroup").read_text().splitlines()[0]
    _, sep, group = membership.partition("::/")
    cap = 8 << 30
    if sep:
        try:
            scoped = int((Path("/sys/fs/cgroup") / group / "memory.max").read_text())
            if scoped > 0:
                return min(cap, scoped)
        except (OSError, ValueError):
            pass
    return cap


def main():
    binary = Path(sys.argv[1]).resolve()
    arms = sys.argv[2].split(",")
    fixture = Path(__file__).resolve().parent / "fixtures/symcount/indexed-copy.tlsf"
    tlsf = ["-T", str(fixture), "--candidate-mode", "only", "--restriction-prepass", "off"]
    ltl = ["-f", "G o", "-i", "i", "-o", "o"]
    cap = 1 << 30
    slots = len(arms)
    legacy = {arm for arm in arms if not arm.startswith("both:")}
    recurrence = next(arm for arm in legacy if arm.endswith(":closure-recurrence"))
    deadline = time.monotonic_ns() // 10**9 + 45
    deadline_ns = deadline * 10**9

    with tempfile.TemporaryDirectory() as tmp:
        scope = Path(tmp) / "scope"
        scope.mkdir()
        (scope / "memory.max").write_text(str(cap))
        (scope / "memory.current").write_text("0")
        env = dict(os.environ, ACACIA_TEST_CGROUP_DIRECTORY=str(scope),
                   ACACIA_TEST_BUDGET_RECORDS="1", ACACIA_OUTER_DEADLINE_MONOTONIC=str(deadline))
        env.pop("ACACIA_TEST_DEFAULT_ARMS", None)
        env.pop("ACACIA_TEST_SERIAL_WORKERS", None)

        def run(label, args, **extra_env):
            directory = Path(tmp) / label
            directory.mkdir()
            result = subprocess.run(
                [str(binary), *args], env=dict(env, ACACIA_PHASE_RECORDS=str(directory), **extra_env),
                capture_output=True, timeout=20,
            )
            rows = [json.loads(line) for path in directory.glob("*.jsonl")
                    for line in path.read_text().splitlines()]
            return result, rows

        def race(label, args, selected, winner=None, helper=None, serial=True, tlsf_parses=None):
            result, rows = run(label, args, **({"ACACIA_TEST_SERIAL_WORKERS": "1"} if serial else {}))
            assert (result.returncode, result.stdout) == (0, b"REALIZABLE\n"), (label, result)
            if tlsf_parses is not None:
                parses = [row for row in rows if row.get("event") == "tlsf_parse"]
                assert len(parses) == tlsf_parses, (label, parses)

            by_pid = {row["worker_pid"]: identity(row) for row in rows
                      if row.get("event") == "worker_spec"}
            expected = {arm + ":frozen-graph" if arm in legacy and arm.count(":") == 2 else arm
                        for arm in selected}
            actual = set(by_pid.values())
            assert actual - {HELPER} == expected - {HELPER} and actual <= expected, (label, actual)
            if helper:
                assert HELPER in actual, (label, "helper was not admitted")
                assert [(row["worker_pid"], row["reason"]) for row in rows
                        if row.get("event") == "obligation_start"] == [
                    (next(pid for pid, arm in by_pid.items() if arm == HELPER), helper)
                ], label
            assert len(actual) == len(by_pid), (label, by_pid)
            events = ["worker_spec", "worker_spawn", "parent_terminal"]
            if serial:
                events += ["worker_start", "terminal_result", "exit"]
            for event in events:
                observed = Counter(row["worker_pid"] for row in rows if row.get("event") == event)
                assert observed == Counter(by_pid.keys()), (label, event, observed)

            accepted, = [row for row in rows if row.get("event") == "parent_winner"]
            pid = accepted["worker_pid"]
            assert pid in by_pid and (winner is None or by_pid[pid] == winner), (label, accepted)
            assert (accepted["reason"], accepted["exit_code"]) == ("accepted", 0), (label, accepted)
            terminal, = [row for row in rows
                         if row.get("event") == "parent_terminal" and row["worker_pid"] == pid]
            assert (terminal["reason"], terminal["exit_code"], terminal["signal"]) == (
                "exit", 0, 0
            ), (label, terminal)
            if not serial:
                return

            limits = {}
            keys = {"rss_share", "max_host_bytes", "max_import_bytes", "max_bdd_nodes",
                    "construction_deadline_mono_ns", "construction_rss_bytes",
                    "max_vertices", "max_edges", "max_provider_bytes", "deadline_mono_ns"}
            for pid, arm in by_pid.items():
                values = {row["key"]: int(row["value"]) for row in rows
                          if row.get("event") == "stage_metric" and row["worker_pid"] == pid
                          and row["key"] in keys}
                assert values.pop("deadline_mono_ns", None) == deadline_ns, (label, arm, values)
                limits[arm] = values
            return limits

        def pinned(selected):
            return ["--arms", ",".join(selected), "--budget-slots", str(slots)]

        def rejected(label, args, message, **extra_env):
            result, rows = run(label, args, **extra_env)
            assert result.returncode == 3 and result.stdout == b"", (label, result)
            assert message in result.stderr, (label, result.stderr)
            assert not any(row.get("event") == "worker_spawn" for row in rows), label

        baseline = race("default", tlsf, arms, helper="eligible")
        race("default-concurrent", tlsf, arms, serial=False)
        share = cap // slots // 2
        assert all(baseline[arm]["rss_share"] == share for arm in (SPOT, OXIDD, COUNT, HELPER))
        assert baseline[recurrence]["max_provider_bytes"] == cap // (slots - 1) // 2
        assert baseline[LIFT]["construction_rss_bytes"] == native_limit() // (slots - 1) // 2 > 0
        assert baseline[COUNT] == {"rss_share": share, "max_vertices": cap // 1024,
                                   "max_edges": cap // 1024}, baseline[COUNT]

        def check_oxidd(limits, divisor):
            construction = cap // divisor // 2
            assert limits[OXIDD] == {
                "rss_share": share,
                "max_host_bytes": construction - construction // 8,
                "max_import_bytes": construction - construction // 8,
                "max_bdd_nodes": construction // 128,
                "construction_deadline_mono_ns": deadline_ns,
            }, limits[OXIDD]

        check_oxidd(baseline, slots - 2)
        for label, removed in [
            ("full-pinned", set()),
            ("no-legacy", legacy),
            ("no-spot-exact", {SPOT, HELPER}),
            ("no-oxidd", {OXIDD}),
            ("no-lift", {LIFT}),
            ("no-count", {COUNT}),
            ("count-only", set(arms) - {COUNT}),
        ]:
            selected = [arm for arm in arms if arm not in removed]
            actual = race(label, tlsf + pinned(selected), selected,
                          winner=COUNT if label == "count-only" else None,
                          helper="eligible" if label == "no-count" else None,
                          tlsf_parses=1 if label in {"no-legacy", "count-only"} else None)
            assert actual == {arm: baseline[arm] for arm in actual}, (label, actual, baseline)
        no_legacy = [arm for arm in arms if arm not in legacy]
        race("no-legacy-concurrent", tlsf + pinned(no_legacy), no_legacy,
             serial=False, tlsf_parses=1)

        alone = race("helper-only", tlsf + pinned([HELPER]), [HELPER],
                     winner=HELPER, helper="preparation")
        assert alone == {HELPER: {"rss_share": share}}, alone
        unpinned = race("count-unpinned", tlsf + ["--arms", COUNT], [COUNT], winner=COUNT)
        assert unpinned[COUNT] == {**baseline[COUNT], "rss_share": cap // 2}, unpinned

        equal = ["--parity-memory-share", "equal"]
        equal_default = race("equal-default", tlsf + equal, arms)
        equal_pinned = race("equal-pinned", tlsf + equal + pinned([OXIDD]), [OXIDD])
        check_oxidd(equal_default, slots - 1)
        assert equal_pinned == {OXIDD: equal_default[OXIDD]}, equal_pinned

        fault = {"ACACIA_TEST_TLSF_PARENT_FAILURE": "1"}
        fallback, _ = run("frontend-fallback", tlsf, **fault)
        assert (fallback.returncode, fallback.stdout) == (0, b"REALIZABLE\n"), fallback
        assert b'"status":"unavailable"' in fallback.stderr, fallback
        for label, selection in [("default", []), ("no-legacy", ["--arms", OXIDD])]:
            rejected("frontend-" + label, tlsf + selection + ["--budget-slots", str(slots)],
                     b"requires default TLSF preparation", **fault)
        rejected("frontend-runnable-count",
                 tlsf + ["--arms", OXIDD, "--budget-slots", str(slots - len(legacy))],
                 b"must equal the default worker count", **fault)
        expired, rows = run("frontend-expired", tlsf + pinned([COUNT]),
                            ACACIA_OUTER_DEADLINE_MONOTONIC="1")
        assert (expired.returncode, expired.stdout) == (2, b""), expired
        assert b'"status":"expired"' in expired.stderr, expired
        assert not any(row.get("event") in {"tlsf_parse", "worker_spawn"} for row in rows), rows

        rejected("extra-arm", tlsf + pinned(arms + ["both:gr1:oxidd"]),
                 b"requires a subset of the default worker list")
        rejected("different-provider", tlsf + pinned(["real:small:backward:closure-recurrence"]),
                 b"requires a subset of the default worker list")
        rejected("invalid-reference", tlsf + pinned([COUNT]) + ["--real-provider", "closure-buchi"],
                 b"closure-buchi requires spot-guarded-sparse")

        small, any_real = "real:small:backward", "real:any:backward"
        effort = ["--translation-effort", f"{small}=low"]
        effort_default = race("effort-default", tlsf + effort, arms)
        effort_count = race("effort-count-only", tlsf + effort + pinned([COUNT]), [COUNT],
                            winner=COUNT, tlsf_parses=1)
        assert effort_count == {COUNT: effort_default[COUNT]}, effort_count
        retained, rows = run("effort-retained", tlsf + effort + pinned([small, SPOT]))
        assert (retained.returncode, retained.stdout) == (0, b"REALIZABLE\n"), retained
        worker, = [row for row in rows if row.get("event") == "worker_spec"
                   and identity(row) == small + ":frozen-graph"]
        assert worker["translation_effort"] == "low", worker
        rejected("unknown-effort", tlsf + pinned([COUNT]) +
                 ["--translation-effort", "real:any:backward=low"], b"unknown translation arm")

        prepass = ["-T", str(fixture.parent.parent / "restrictions/scalar-output.tlsf"),
                   "--budget-slots", "3", "--arms"]
        reference = {"ACACIA_TEST_DEFAULT_ARMS": ",".join([small, any_real, SPOT])}
        for label, selection in [("removed", [any_real, SPOT]),
                                 ("reordered", [any_real, small, SPOT])]:
            rejected("prepass-" + label, prepass + [",".join(selection)],
                     b"would move the restriction prepass to another real arm", **reference)
        allowed, _ = run("prepass-off", prepass + [any_real, "--restriction-prepass", "off"],
                         **reference)
        assert (allowed.returncode, allowed.stdout) == (0, b"REALIZABLE\n"), allowed

        ltl_slots = slots - 2  # GR(1) and count require TLSF.
        raw = race("ltl-pinned", ltl + ["--arms", SPOT, "--budget-slots", str(ltl_slots)], [SPOT])
        assert raw == {SPOT: {"rss_share": cap // ltl_slots // 2}}, raw
        rejected("ltl-tlsf-count", ltl + pinned([SPOT]), b"must equal the default worker count")
        controller = Path(tmp) / "controller.aag"
        rejected("synthesis", ltl + ["--arms", HELPER, "--budget-slots", str(ltl_slots),
                                    "-s", str(controller)],
                 b"only supported in decision mode")
        assert not controller.exists()

        for bad in ("0", "-1", "1.5", "2x", "999999999999999999999999999999"):
            rejected("numeric-" + bad, tlsf + ["--budget-slots", bad],
                     b"expects a positive integer")
        for bad in ("1", str(slots + 1), str(2 * sys.maxsize + 1)):
            rejected("count-" + bad, tlsf + ["--arms", LIFT, "--budget-slots", bad],
                     b"must equal the default worker count")

    print("Default and pinned ablations matched worker limits, RSS shares and deadlines")


if __name__ == "__main__":
    main()
