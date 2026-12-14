"""Fake v2 files and lifecycle events; never contact the host's systemd manager."""
from contextlib import ExitStack
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import threading
import time
from types import SimpleNamespace

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "benchmarking"))
import benchlib  # noqa: E402
import scope_memory as memory  # noqa: E402


def files(cgroup, events, peak=4096):
    for name, value in {"memory.peak": str(peak), "memory.events": events,
                        "cgroup.events": "populated 0\n", "cgroup.kill": "",
                        "cgroup.procs": ""}.items():
        (cgroup / name).write_text(value)


@pytest.mark.parametrize("outcome,status,events,group", [
    ("normal", 0, "oom 0\noom_kill 0\noom_group_kill 0\n", True),
    ("timeout", 9, "oom 0\noom_kill 0\noom_group_kill 0\n", True),
    ("signal", 15, "oom 0\noom_kill 0\noom_group_kill 0\n", True),
    ("child-oom", 0, "oom 1\noom_kill 1\noom_group_kill 0\n", False),
    ("invocation-oom", 9, "oom 1\noom_kill 3\noom_group_kill 1\n", True),
])
def test_owner_retains_cgroup_for_external_read_after_every_exit(
        monkeypatch, tmp_path, outcome, status, events, group):
    base = tmp_path / "scope"
    base.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    if outcome == "timeout":
        (state / "cancel").touch()
    monkeypatch.setattr(memory, "current_cgroup", lambda: base)
    monkeypatch.setattr(memory.os, "fork", lambda: 1234)
    monkeypatch.setattr(memory.os, "kill", lambda *args: None)
    waits = []
    def wait4(pid, flags):
        waits.append(pid)
        if outcome == "timeout" and len(waits) == 1:
            return 0, 0, SimpleNamespace(ru_maxrss=0, ru_utime=0, ru_stime=0)
        return pid, status, SimpleNamespace(ru_maxrss=2, ru_utime=1.25, ru_stime=0.25)
    monkeypatch.setattr(memory.os, "wait4", wait4)
    mkdir = pathlib.Path.mkdir
    def fake_mkdir(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.name == "invocation":
            files(path, events)
    monkeypatch.setattr(pathlib.Path, "mkdir", fake_mkdir)
    deleted = []
    def remove(path):
        assert (state / "ack").exists(), "cgroup deleted before external collection"
        assert (path / "memory.max").read_text() == "8589934592"
        assert (path / "memory.swap.max").read_text() == "0"
        assert (path / "memory.oom.group").read_text() == ("1" if group else "0")
        deleted.append(path)
        shutil.rmtree(path)
    monkeypatch.setattr(pathlib.Path, "rmdir", remove)
    observer = memory.MemoryObserver(state)
    code = memory.own_invocation(state, ["fake-solver"], "8G", "0", oom_group=group)
    observer.close()
    assert code == (128 + status if status in {9, 15} else 0)
    assert observer.snapshot["workload_returncode"] == memory.os.waitstatus_to_exitcode(status)
    assert deleted == [base / "invocation"]
    assert observer.snapshot["memory_peak_bytes"] == 4096
    assert observer.snapshot["max_process_rss_bytes"] == 2048
    assert observer.snapshot["cpu_seconds"] == 1.5
    assert json.loads(observer.snapshot["scope_memory_events"])["oom_kill"] == (
        1 if outcome == "child-oom" else 3 if outcome == "invocation-oom" else 0)
    assert (base / "cgroup.subtree_control").read_text() == "+memory"
    assert (base / "observer/cgroup.procs").read_text() == str(memory.os.getpid())


def assert_incomplete_scope(snapshot, reason):
    assert snapshot["memory_peak_bytes"] is None
    assert snapshot["scope_memory_events"] == ""
    assert snapshot["scope_memory_peak_missing_reason"] == reason
    assert snapshot["scope_memory_events_missing_reason"] == reason
    row = memory.memory_fields(SimpleNamespace(**snapshot))
    statistic = memory.memory_statistic([row], "scope_memory_peak_bytes")
    assert (statistic["numerator"], statistic["denominator"]) == (0, 1)
    assert statistic["missing_reasons"] == {reason: 1}
    assert statistic["median_bytes"] is None
    assert statistic["max_bytes"] is None


@pytest.mark.parametrize("failure", [
    "failed-drain", "invocation-mkdir", "memory.max", "memory.swap.max", "memory.oom.group",
    "started.json", "fork", "wait4", "cancel-kill", "cgroup.kill", "cgroup.events", "missing-populated",
    "invalid-populated",
])
def test_owner_errors_with_readable_cgroup_never_publish_complete_memory(
        monkeypatch, tmp_path, failure):
    base = tmp_path / "scope"
    base.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    monkeypatch.setattr(memory, "current_cgroup", lambda: base)
    def fork():
        if failure == "fork":
            raise OSError("fork failed before final drain")
        return 1234
    monkeypatch.setattr(memory.os, "fork", fork)
    monkeypatch.setattr(memory.os, "kill", lambda *args: None)
    if failure == "cancel-kill":
        (state / "cancel").touch()
    waits = []
    def wait4(pid, flags):
        waits.append(flags)
        if failure == "cancel-kill" and len(waits) == 1:
            return 0, 0, SimpleNamespace(ru_maxrss=0, ru_utime=0, ru_stime=0)
        if failure == "wait4" and len(waits) == 1:
            raise OSError("wait4 failed before final drain")
        return pid, 0, SimpleNamespace(ru_maxrss=2, ru_utime=1.25, ru_stime=0.25)
    monkeypatch.setattr(memory.os, "wait4", wait4)
    mkdir = pathlib.Path.mkdir
    configured = []
    def fake_mkdir(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.name == "invocation":
            files(path, "oom 1\noom_kill 1\n")
            configured.append(path)
            if failure == "failed-drain":
                (path / "cgroup.events").write_text("populated 1\n")
            elif failure == "missing-populated":
                (path / "cgroup.events").write_text("frozen 0\n")
            elif failure == "invalid-populated":
                (path / "cgroup.events").write_text("populated invalid\n")
            elif failure == "invocation-mkdir":
                raise FileExistsError("invocation cgroup already exists")
    monkeypatch.setattr(pathlib.Path, "mkdir", fake_mkdir)
    write_text = pathlib.Path.write_text
    def failing_write(path, *args, **kwargs):
        if configured and (path.name == failure
                           or failure == "cancel-kill" and path.name == "cgroup.kill"
                           or failure == "started.json" and path.name == "started.tmp"):
            raise OSError(f"{failure} failed before final drain")
        return write_text(path, *args, **kwargs)
    monkeypatch.setattr(pathlib.Path, "write_text", failing_write)
    read_text = pathlib.Path.read_text
    def failing_read(path, *args, **kwargs):
        if failure == "cgroup.events" and path.name == failure:
            raise OSError("cgroup.events failed before final drain")
        return read_text(path, *args, **kwargs)
    monkeypatch.setattr(pathlib.Path, "read_text", failing_read)
    # A stopped observer makes publication/ack deterministic without host cgroups or sleeps.
    observer = memory.MemoryObserver(state)
    observer.close()
    publish = memory.atomic_json
    def collect_final(path, value):
        publish(path, value)
        if path.name == "ready.json":
            observer.collect(value)
    monkeypatch.setattr(memory, "atomic_json", collect_final)
    if failure == "failed-drain":
        import itertools
        ticks = itertools.count(0, 4)
        monkeypatch.setattr(memory.time, "monotonic", lambda: next(ticks))
    memory.own_invocation(state, ["solver"], "8G", "0")
    ready = json.loads((state / "ready.json").read_text())
    reason = ("workload cgroup did not empty" if failure == "failed-drain" else
              "invocation cgroup already exists" if failure == "invocation-mkdir" else
              "missing or invalid populated state" if failure.endswith("-populated") else
              f"{failure} failed before final drain")
    assert ready["error"] == reason
    assert ready["cgroup"] == str(base / "invocation")
    assert (base / "invocation/memory.peak").read_text() == "4096"
    if failure == "failed-drain":
        assert (base / "invocation/cgroup.events").read_text() == "populated 1\n"
    assert_incomplete_scope(observer.snapshot, reason)
    assert (state / "ack").exists()
    if failure in {"wait4", "cancel-kill"}:
        assert waits == [memory.os.WNOHANG, 0]
    elif failure in {"failed-drain", "cgroup.kill", "cgroup.events",
                     "missing-populated", "invalid-populated"}:
        assert waits == [memory.os.WNOHANG]
    if waits:
        assert observer.snapshot["max_process_rss_bytes"] == 2048
        assert not observer.snapshot["max_process_rss_missing_reason"]
        assert memory.memory_statistic([memory.memory_fields(SimpleNamespace(**observer.snapshot))],
                                       "max_process_rss_bytes")["numerator"] == 1
    else:
        assert observer.snapshot["max_process_rss_bytes"] is None
        assert observer.snapshot["max_process_rss_missing_reason"] == reason


@pytest.mark.parametrize("phase", ["before", "after", "removed-after"])
def test_peak_and_events_require_empty_cgroup_throughout_read(monkeypatch, tmp_path, phase):
    files(tmp_path, "oom 0\noom_kill 0\n")
    read_text = pathlib.Path.read_text
    checks = []
    def read_state(path, *args, **kwargs):
        if path.name == "cgroup.events":
            checks.append(path)
            if phase == "removed-after" and len(checks) == 2:
                raise OSError("drain state disappeared")
            if phase == "before" and len(checks) == 1 or phase == "after" and len(checks) == 2:
                return "populated 1\n"
        return read_text(path, *args, **kwargs)
    monkeypatch.setattr(pathlib.Path, "read_text", read_state)
    reason = ("cgroup.events: drain state disappeared" if phase == "removed-after" else
              "cgroup.events: workload cgroup did not empty")
    assert_incomplete_scope(memory.read_memory(tmp_path), reason)


@pytest.mark.parametrize("state", [None, "frozen 0\n", "populated invalid\n", "invalid\n"])
def test_unreadable_or_invalid_drain_state_excludes_peak_and_events(tmp_path, state):
    files(tmp_path, "oom 0\noom_kill 0\n")
    if state is None:
        (tmp_path / "cgroup.events").unlink()
    else:
        (tmp_path / "cgroup.events").write_text(state)
    snapshot = memory.read_memory(tmp_path)
    reason = snapshot["scope_memory_peak_missing_reason"]
    assert reason.startswith("cgroup.events:")
    assert_incomplete_scope(snapshot, reason)


@pytest.mark.parametrize("peak", [0, -1, (1 << 64) - 1, "max", "invalid"])
def test_missing_or_zero_peaks_are_never_fabricated(tmp_path, peak):
    files(tmp_path, "oom 1\noom_kill 1\n", peak)
    result = memory.read_memory(tmp_path)
    assert result["memory_peak_bytes"] is None
    assert result["scope_memory_peak_missing_reason"]
    assert json.loads(result["scope_memory_events"])["oom_kill"] == 1
    (tmp_path / "memory.peak").unlink()
    assert memory.read_memory(tmp_path)["memory_peak_bytes"] is None


def test_one_statistic_can_be_missing_without_erasing_another(tmp_path):
    files(tmp_path, "oom 0\noom_kill 0\n")
    (tmp_path / "memory.events").unlink()
    result = memory.read_memory(tmp_path)
    assert result["memory_peak_bytes"] == 4096
    assert result["scope_memory_events_missing_reason"]


@pytest.mark.parametrize("timeout,exit_code,workload_code,kills,limited,front", [
    (False, 0, 0, 0, False, "solver"), (True, 124, -9, 0, False, "solver"),
    (False, 0, 0, 1, False, "solver"), (False, 137, -9, 3, True, "solver"),
    (False, 143, -15, 0, False, "solver"), (False, 143, 143, 0, False, "solver"),
    (False, 1, 1, 1, True, "solver"),
    (False, 0, 0, 0, False, "ltlsynt-T"),
    (False, 0, 0, 1, False, "acacia1x-T"),
    (False, 0, 0, None, False, "acacia1x-T"),
    (False, -9, 0, 0, False, "acacia1x-T"), (False, 0, 1, 0, False, "acacia1x-T"),
])
def test_existing_runner_collects_before_stop_and_uses_fresh_scope(
        monkeypatch, tmp_path, timeout, exit_code, workload_code, kills, limited, front):
    monkeypatch.setattr(benchlib, "ROOT", tmp_path)
    groups, stopped = [], []
    capture_bytes = front == "solver"

    def run(cmd, cap, env, capture_filter, capture_consumer, **kwargs):
        assert kwargs["capture_bytes"] is capture_bytes
        unit = next(arg for arg in cmd if arg.startswith("--unit="))
        assert unit not in groups
        groups.append(unit)
        assert "--oom-group" not in cmd
        assert "--property=Delegate=yes" in cmd
        assert "--property=MemoryMax=infinity" in cmd
        assert cmd[cmd.index("--memory-max") + 1] == "8G"
        state = pathlib.Path(cmd[cmd.index("--state") + 1])
        cgroup = tmp_path / f"invocation-{len(groups)}"
        cgroup.mkdir()
        files(cgroup, f"oom {kills}\noom_kill {kills}\n")
        memory.atomic_json(state / "ready.json", {"cgroup": str(cgroup),
                                                   "max_process_rss_bytes": 2048,
                                                   "workload_returncode": workload_code})
        if timeout:
            kwargs["timeout_handler"]()
            assert (state / "cancel").exists()
        for _ in range(100):
            if (state / "ack").exists():
                break
            time.sleep(0.01)
        assert (state / "ack").exists()
        shutil.rmtree(cgroup)
        return benchlib.RunResult("UNREALIZABLE\n" if exit_code == 1 else
                                  "REALIZABLE\n" if exit_code in (0, -9) else "", "", exit_code,
                                  0.1, timeout)
    monkeypatch.setattr(benchlib, "run_process_group", run)
    monkeypatch.setattr(benchlib, "_stop_user_scope", stopped.append)
    for _ in range(2):
        result = benchlib.run_systemd_scope([front], 17, "8G", capture_bytes=capture_bytes)
        assert result.memory_peak_bytes == 4096
        assert result.max_process_rss_bytes == 2048
        assert result.resource_limited == limited
        expected = (124 if timeout else -9 if exit_code < 0 else
                    125 if exit_code == 0 and workload_code != 0 else workload_code)
        if front == "acacia1x-T":
            assert result.stdout == "REALIZABLE\n"
            expected_answer = "RESOURCE_LIMIT" if kills else "UNKNOWN" if kills is None else "ERROR"
            assert benchlib.classify_run(result, "acacia1x", cav_front=True) == expected_answer
        assert result.returncode == expected
        spec = importlib.util.spec_from_file_location(
            "memory_coverage", ROOT / "benchmarking/run-syntcomp26-coverage.py")
        coverage = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(coverage)
        if exit_code == 143:
            assert coverage.normalize_result(result) == (
                ("CRASH", "signal:15") if workload_code < 0 else ("ERROR", ""))
        if exit_code == 1:
            assert coverage.normalize_result(result) == ("MEMOUT", "memory")
        assert result.scope_memory_peak_source == "cgroup-v2/memory.peak"
        assert not result.scope_memory_peak_missing_reason
    assert len(groups) == len(stopped) == 2


@pytest.mark.parametrize("signum,at_launch", [
    (None, False),
    *((signum, at_launch) for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
      for at_launch in (False, True)),
])
def test_scoped_interruption_and_timeout_drain_both_pipes(tmp_path, signum, at_launch):
    script = tmp_path / "scope.py"
    script.write_text("""\
import os, signal, sys, time
from pathlib import Path
state = Path(sys.argv[1])
Path(sys.argv[2]).touch()
while not (state / 'cancel').exists():
    time.sleep(.005)
signal.setitimer(signal.ITIMER_REAL, .5)
assert os.write(1, b'o' * (256 * 1024)) == 256 * 1024
assert os.write(2, b'e' * (256 * 1024)) == 256 * 1024
signal.setitimer(signal.ITIMER_REAL, 0)
Path(sys.argv[2]).write_text('drained')
(state / 'ready.json').write_text('{}')
while not (state / 'ack').exists():
    time.sleep(.005)
""")
    ready = tmp_path / "ready"
    driver = f"""\
import signal, subprocess, sys
from pathlib import Path
sys.path.insert(0, {str(ROOT / "benchmarking")!r})
import benchlib
original = benchlib.run_process_group
popen = subprocess.Popen

def start(*args, **kwargs):
    child = popen(*args, **kwargs)
    if {at_launch!r}:
        signal.raise_signal({int(signum or 0)})
    return child

def run(cmd, *args, **kwargs):
    state = cmd[cmd.index("--state") + 1]
    result = original([sys.executable, {str(script)!r}, state, {str(ready)!r}], *args, **kwargs)
    sys.stdout.buffer.write(result.raw_stdout)
    sys.stderr.buffer.write(result.raw_stderr)
    return result

benchlib.run_process_group = run
benchlib._stop_user_scope = lambda unit: None
subprocess.Popen = start
result = benchlib.run_systemd_scope(["acacia1x-T"], {.2 if signum is None else 20}, "8G",
                                    scratch_root=Path({str(tmp_path)!r}), capture_bytes=True)
assert result.timed_out and result.returncode == 124
"""
    with subprocess.Popen([sys.executable, "-c", driver], stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            if signum is not None and not at_launch:
                deadline = time.monotonic() + 3
                while not ready.exists() and process.poll() is None and time.monotonic() < deadline:
                    time.sleep(.005)
                assert ready.exists()
                process.send_signal(signum)
            stdout, stderr = process.communicate(timeout=5)
        finally:
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=5)
    assert process.returncode == (128 + signum if signum is not None else 0), stderr[-500:]
    assert ready.read_text() == "drained"
    assert (stdout, stderr) == (b"o" * (256 * 1024), b"e" * (256 * 1024))


@pytest.mark.parametrize("capture", ["raw", "filter", "consumer"])
def test_scoped_fallback_stops_named_scope_while_draining(monkeypatch, tmp_path, capture):
    popen = subprocess.Popen
    owners, stopped, consumed = [], [], []
    stdout = "o" * (256 * 1024) + "\n"
    stderr = "e" * (256 * 1024) + "\n"
    release = tmp_path / "release"
    script = """\
import os, signal, sys, time
from pathlib import Path

def term(*_):
    for fd, byte in ((1, b'o'), (2, b'e')):
        os.write(fd, byte * (256 * 1024) + b'\\n')
    sys.exit(0)

signal.signal(signal.SIGTERM, term)
release = Path(sys.argv[1])
while not release.exists():
    time.sleep(.005)
try:
    os.write(1, b'late line\\n')
except BrokenPipeError:
    sys.exit(0)
sys.exit(1)
"""
    with ExitStack() as stack:
        pipes = [os.pipe(), os.pipe()]
        readers = [stack.enter_context(os.fdopen(fd, "rb", buffering=0)) for fd, _ in pipes]
        writers = [stack.enter_context(os.fdopen(fd, "wb", buffering=0)) for _, fd in pipes]
        holder = popen([sys.executable, "-c", script, str(release)],
                       stdout=writers[0], stderr=writers[1], start_new_session=True)

        def start(cmd, **kwargs):
            unit = next(arg.removeprefix("--unit=") for arg in cmd if arg.startswith("--unit="))
            owner = popen([sys.executable, "-c", "print('owner exited'); raise SystemExit(125)"],
                          **{**kwargs, "stdout": writers[0], "stderr": writers[1]})
            for writer in writers:
                writer.close()
            owner.stdout, owner.stderr = readers
            owners.append((unit, owner))
            return owner

        def stop(unit):
            expected, owner = owners[0]
            assert unit == expected and owner.wait(timeout=1) == 125
            assert holder.poll() is None and os.getsid(holder.pid) != owner.pid
            stopped.append(unit)
            if capture != "consumer":
                holder.terminate()
                assert holder.wait(timeout=1) == 0

        monkeypatch.setattr(benchlib.subprocess, "Popen", start)
        monkeypatch.setattr(benchlib, "_stop_user_scope", stop)
        try:
            result = benchlib.run_systemd_scope(
                ["solver"], .1, "8G", scratch_root=tmp_path, capture_bytes=capture == "raw",
                capture_filter=(lambda line: True) if capture == "filter" else None,
                capture_consumer=consumed.append if capture == "consumer" else None,
            )
            assert result.timed_out and result.returncode == 124
            assert stopped == [owners[0][0]]
            assert result.seconds < 8
            assert all(reader.closed for reader in readers)
            if capture == "consumer":
                release.touch()
                assert holder.wait(timeout=1) == 0
                assert consumed == ["owner exited\n"]
            else:
                assert (result.stdout, result.stderr) == ("owner exited\n" + stdout, stderr)
                if capture == "raw":
                    assert (result.raw_stdout, result.raw_stderr) == (result.stdout.encode(), stderr.encode())
        finally:
            if holder.poll() is None:
                holder.kill()
            holder.wait(timeout=2)


def test_unjoined_capture_reader_vetoes_a_decisive_exit():
    release = threading.Event()

    def retain(line):
        if line == "block\n":
            release.wait(10)
        return True

    try:
        result = benchlib.run_process_group(
            [sys.executable, "-c", "import sys; print('block'); print('REALIZABLE', file=sys.stderr)"],
            .1, capture_filter=retain, stop_scope=lambda: None,
        )
        assert result.stderr == "REALIZABLE\n"
        assert result.returncode == 125 and not result.timed_out
        assert benchlib.classify_run(result) == "ERROR"
    finally:
        release.set()


def test_non_linux_reports_unsupported_without_attempting_systemd(monkeypatch):
    monkeypatch.setattr(benchlib.sys, "platform", "darwin")
    monkeypatch.setattr(benchlib, "run_process_group",
                        lambda *args, **kwargs: benchlib.RunResult("", "", 0, 0.1, False))
    result = benchlib.run_systemd_scope(["solver"], 1, "8G")
    assert result.memory_peak_bytes is None and result.max_process_rss_bytes is None
    assert "unsupported" in result.scope_memory_peak_missing_reason
    assert "unsupported" in result.max_process_rss_missing_reason


def test_reports_suppress_memout_only_median_and_disclose_each_statistic():
    rows = [{"result": "REALIZABLE", "scope_memory_peak_bytes": "",
             "scope_memory_peak_missing_reason": "peak file missing", "max_process_rss_bytes": "1024",
             "max_process_rss_source": memory.RSS_SOURCE},
            {"result": "MEMOUT", "scope_memory_peak_bytes": "8589934592",
             "scope_memory_peak_source": "cgroup-v2/memory.peak", "memory_cgroup": "/invocation",
             "max_process_rss_bytes": "", "max_process_rss_missing_reason": "legacy reporter killed"}]
    for column, reason in (("scope_memory_peak_bytes", "peak file missing"),
                           ("max_process_rss_bytes", "legacy reporter killed")):
        statistic = memory.memory_statistic(rows, column)
        assert (statistic["numerator"], statistic["denominator"]) == (1, 2)
        assert statistic["median_bytes"] is None
        assert statistic["missing_reasons"] == {reason: 1}
        assert "MEMOUT" in statistic["selection_bias"]
    spec = importlib.util.spec_from_file_location("memory_threeway", ROOT / "benchmarking/tools/threeway-join.py")
    join = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(join)
    summary = join.peak_memory({"rows": {str(i): row for i, row in enumerate(rows)}})
    assert summary["median_mib"] is None
    assert summary["process_rss"]["numerator"] == 1
    assert summary["scope"]["denominator"] == 2


def test_complete_cohort_has_median_and_no_selection_bias():
    result = memory.memory_statistic([{"scope_memory_peak_bytes": value,
                                     "scope_memory_peak_source": "cgroup-v2/memory.peak",
                                     "memory_cgroup": "/invocation"} for value in ("1024", "2048")], "scope_memory_peak_bytes")
    assert result["median_bytes"] == 1536
    assert result["numerator"] == result["denominator"] == 2
    assert result["missing_reasons"] == {}




def test_numeric_report_rows_keep_coverage_counts():
    result = memory.memory_statistic([{"scope_memory_peak_bytes": 4096.0,
                                     "scope_memory_peak_source": "cgroup-v2/memory.peak",
                                     "memory_cgroup": "/invocation"}],
                                   "scope_memory_peak_bytes")
    assert result["numerator"] == result["denominator"] == 1
    assert result["median_bytes"] == 4096




@pytest.mark.parametrize("column,source,cgroup", [
    ("scope_memory_peak_bytes", "", "/invocation"),
    ("scope_memory_peak_bytes", "systemd journal", "/invocation"),
    ("scope_memory_peak_bytes", "cgroup-v2/memory.peak", ""),
    ("max_process_rss_bytes", "", ""),
    ("max_process_rss_bytes", "virtual reservation", ""),
])
def test_numeric_observations_without_valid_provenance_are_excluded(column, source, cgroup):
    row = {column: "4096", column.removesuffix("_bytes") + "_source": source,
           "memory_cgroup": cgroup}
    statistic = memory.memory_statistic([row], column)
    assert statistic["numerator"] == 0
    assert statistic["denominator"] == 1
    assert statistic["missing_reasons"] == {"missing or invalid collection provenance": 1}
    assert statistic["median_bytes"] is None


@pytest.mark.parametrize("column", ["scope_memory_peak_bytes", "max_process_rss_bytes"])
def test_explicit_missing_reason_overrides_numeric_observation_with_valid_provenance(column):
    row = {column: "4096", "scope_memory_peak_source": "cgroup-v2/memory.peak",
           "memory_cgroup": "/invocation", "max_process_rss_source": memory.RSS_SOURCE,
           column.removesuffix("_bytes") + "_missing_reason": "collection failed"}
    statistic = memory.memory_statistic([row], column)
    assert statistic["numerator"] == 0
    assert statistic["missing_reasons"] == {"collection failed": 1}
    assert statistic["median_bytes"] is None


@pytest.mark.parametrize("field", ["scope_unit", "binary_sha256", "scope_memory_peak_bytes"])
def test_sidecar_provenance_is_bound_to_the_primary_observation(tmp_path, field):
    path = tmp_path / "run.tsv"
    row = {**dict.fromkeys(memory.MEMORY_KEYS, ""),
           "scope_memory_peak_bytes": "4096", "scope_unit": "acacia-test.scope",
           "scope_memory_peak_source": "cgroup-v2/memory.peak", "memory_cgroup": "/invocation"}
    memory.write_memory_sidecar(path, [row])
    primary = {column: row[column] for column in memory.MEMORY_KEYS}
    memory.load_memory_sidecar(path, [primary])
    assert memory.memory_statistic([primary], "scope_memory_peak_bytes")["numerator"] == 1
    changed = {column: row[column] for column in memory.MEMORY_KEYS}
    changed[field] = "8192" if field.endswith("_bytes") else "different"
    memory.load_memory_sidecar(path, [changed])
    assert memory.memory_statistic([changed], "scope_memory_peak_bytes")["numerator"] == 0


@pytest.mark.parametrize("hung", [False, True])
def test_timeout_signals_only_parent_then_enforces_one_cleanup_window(
        monkeypatch, tmp_path, hung):
    base = tmp_path / "scope"
    base.mkdir()
    state = tmp_path / "state"
    state.mkdir()
    clock = [10.0]
    monkeypatch.setattr(memory.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(memory.time, "sleep", lambda seconds: clock.__setitem__(0, clock[0] + .01))
    memory.request_cancel(state)
    deadline = json.loads((state / "cancel").read_text())["cleanup_deadline"]
    assert deadline == 10.5
    clock[0] += .1  # Owner scheduling delay consumes, rather than restarts, the allowance.
    memory.request_cancel(state)
    assert json.loads((state / "cancel").read_text())["cleanup_deadline"] == deadline
    monkeypatch.setattr(memory, "current_cgroup", lambda: base)
    monkeypatch.setattr(memory.os, "fork", lambda: 1234)
    lifecycle = []
    monkeypatch.setattr(memory.os, "kill", lambda pid, sig: lifecycle.append(("signal", pid, sig)))
    mkdir = pathlib.Path.mkdir
    def create(path, *args, **kwargs):
        mkdir(path, *args, **kwargs)
        if path.name == "invocation":
            files(path, "oom 0\noom_kill 0\n")
    monkeypatch.setattr(pathlib.Path, "mkdir", create)
    write = pathlib.Path.write_text
    def record_kill(path, *args, **kwargs):
        if path.name == "cgroup.kill" and args[0] == "1":
            lifecycle.append(("kill", clock[0]))
        return write(path, *args, **kwargs)
    monkeypatch.setattr(pathlib.Path, "write_text", record_kill)
    def wait4(pid, flags):
        assert flags == memory.os.WNOHANG
        if (hung and any(event[0] == "kill" for event in lifecycle)
                or not hung and clock[0] >= 10.2):
            lifecycle.append(("exit", clock[0]))
            return pid, 9 if hung else 2 << 8, SimpleNamespace(
                ru_maxrss=2, ru_utime=1.25, ru_stime=.25)
        return 0, 0, None
    monkeypatch.setattr(memory.os, "wait4", wait4)
    observer = memory.MemoryObserver(state)
    observer.close()
    publish = memory.atomic_json
    def collect(path, value):
        publish(path, value)
        if path.name == "ready.json":
            lifecycle.append(("collect", clock[0]))
            observer.collect(value)
    monkeypatch.setattr(memory, "atomic_json", collect)
    def remove(path):
        assert (state / "ack").exists()
        lifecycle.append(("delete", clock[0]))
        shutil.rmtree(path)
    monkeypatch.setattr(pathlib.Path, "rmdir", remove)
    assert memory.own_invocation(state, ["solver"], "8G", "0") == (137 if hung else 2)
    assert [event for event in lifecycle if event[0] == "signal"] == [
        ("signal", 1234, signal.SIGTERM)]
    first_kill = next(event[1] for event in lifecycle if event[0] == "kill")
    assert deadline <= first_kill < deadline + .02 if hung else first_kill < deadline
    events = [event[0] for event in lifecycle]
    assert events.index("exit") < events.index("collect") < events.index("delete")
    assert observer.snapshot["memory_peak_bytes"] == 4096
    assert json.loads(observer.snapshot["scope_memory_events"]) == {"oom": 0, "oom_kill": 0}
