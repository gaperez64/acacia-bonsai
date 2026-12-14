#!/usr/bin/env python3
"""Small shared helpers for Acacia benchmark scripts."""

from __future__ import annotations
import csv
import datetime as dt
import pathlib
import statistics
import importlib.util
import io
import json
import os
import re
import selectors
import signal
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass, replace
from typing import Callable

VERDICT_RE = re.compile(r"(?:^[ \t]*|\]\s)(UNREALIZABLE|REALIZABLE)\s*$", re.MULTILINE)
TOOL_EXIT_CODES = {
    "acacia": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 2},
    # Acacia v1 reports UNKNOWN as 3, not 2.
    "acacia1x": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 3},
    "ltlsynt": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 2},
}
CAV_TLSF_FRONTS = frozenset({"acacia1x-T", "ltlsynt-T"})
CAV_FAILURE_RE = re.compile(
    r"^[ \t]*(?:\[[^\]\r\n]+\][ \t]*)?"
    r"(?:(?:UNKNOWN|TIMEOUT|MEMOUT|RESOURCE_LIMIT|CRASH|Killed|ERROR)[ \t\r]*$|ERROR:)"
    r"|\bparse error:|^[ \t]*(?:syntax error[, :]|invalid TLSF parameter assignment:"
    r"|TLSF conversion failed |ltlsynt setup failed:|Acacia v1 launch failed:)"
    r"|system model, but TARGET declares ",
    re.MULTILINE | re.IGNORECASE,
)
ROOT = pathlib.Path(__file__).resolve().parents[1]


def load_tool(relative: str):
    """Load a repository tool once, including scripts with hyphenated names."""
    path = ROOT / relative
    name = "acacia_tool_" + relative.replace("/", "_").replace("-", "_").replace(".", "_")
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            raise ValueError(f"cannot load tool {path}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except BaseException:
            del sys.modules[name]
            raise
    return sys.modules[name]


def dispatch_mode(modes, argv=None):
    """Dispatch an explicit mode, leaving a tool's original default CLI intact."""
    arguments = list(sys.argv[1:] if argv is None else argv)
    if not arguments or arguments[0] not in modes:
        return None
    mode = modes[arguments[0]]
    previous = sys.argv
    try:
        sys.argv = [previous[0] + " " + arguments[0], *arguments[1:]]
        return mode() or 0
    finally:
        sys.argv = previous


def build_option(build_dir, name):
    """Read a Meson option, returning None for missing or unreadable metadata."""
    try:
        options_path = pathlib.Path(build_dir) / "meson-info" / "intro-buildoptions.json"
        options = json.loads(options_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(options, list):
        return None
    return next(
        (
            option.get("value")
            for option in options
            if isinstance(option, dict) and option.get("name") == name
        ),
        None,
    )


def build_preset(build_dir) -> str | None:
    """Return the recorded configuration name, or None for an unnamed build."""
    value = build_option(build_dir, "acacia_preset")
    return value if isinstance(value, str) and value else None


def _corpus_path(value) -> pathlib.Path | None:
    if isinstance(value, (str, pathlib.Path)) and str(value).strip():
        return pathlib.Path(value).expanduser().resolve()
    return None


def _recorded_corpus() -> str | None:
    try:
        return (ROOT / ".acacia-tlsf-corpus-path").read_text(encoding="utf-8").strip()
    except OSError:
        return None


CORPUS_MARKER = ".acacia-tlsf-corpus"


def tlsf_corpus_candidates(explicit=None, build_dir=None, env=None) -> list[tuple[str, object, bool]]:
    """The (mechanism, raw value, needs_marker) triples consulted, in order.

    Only the recorded pointer needs the marker: the other three were named by
    the operator for this run, and second-guessing them would be unhelpful,
    while the pointer is a leftover record that must be shown to still describe
    a corpus materialize actually produced.
    """
    if env is None:
        env = os.environ
    return [
        ("--tlsf-corpus", explicit, False),
        ("ACACIA_TLSF_CORPUS", env.get("ACACIA_TLSF_CORPUS"), False),
        ("acacia_tlsf_corpus_dir", build_option(build_dir, "acacia_tlsf_corpus_dir"), False),
        (f"{CORPUS_MARKER}-path", _recorded_corpus(), True),
    ]


def _corpus_rejection(corpus: pathlib.Path | None, needs_marker: bool) -> str | None:
    """Why this candidate cannot be used, or None when it can."""
    if corpus is None:
        return "is unset"
    if not corpus.is_dir():
        return f"names {corpus}, which is not a directory"
    if needs_marker and not (corpus / CORPUS_MARKER).is_file():
        return f"names {corpus}, which carries no {CORPUS_MARKER} marker"
    return None


def tlsf_corpus_dir(explicit=None, build_dir=None, env=None) -> pathlib.Path | None:
    """Resolve flag, environment, Meson option, then the recorded corpus.

    A mechanism naming a directory that is not there is skipped rather than
    returned, so a stale setting cannot mask a live one, and cannot turn into a
    per-instance "TLSF source is absent" mystery further down.
    """
    for _, value, needs_marker in tlsf_corpus_candidates(explicit, build_dir, env):
        corpus = _corpus_path(value)
        if _corpus_rejection(corpus, needs_marker) is None:
            return corpus
    return None


def tlsf_corpus_diagnosis(explicit=None, build_dir=None, env=None) -> str:
    """Say what was consulted and why none of it produced a corpus directory."""
    tried = []
    for mechanism, value, needs_marker in tlsf_corpus_candidates(explicit, build_dir, env):
        rejection = _corpus_rejection(_corpus_path(value), needs_marker)
        if rejection is None:
            return ""  # something resolved; there is nothing to explain
        tried.append(f"{mechanism} {rejection}")
    return "; ".join(tried)


def tlsf_failure(key, detail) -> str:
    """Explain a missing TLSF source and the shared ways to locate its corpus."""
    suite, instance = key
    return (
        f"GATE FAIL: {suite}/{instance} needs its TLSF source, but {detail}; "
        "run `python3 benchmarking/syntcomp-corpus.py materialize --out DIR` "
        "and export ACACIA_TLSF_CORPUS=DIR or configure the build with "
        "-Dacacia_tlsf_corpus_dir=DIR"
    )


@dataclass(frozen=True)
class RunResult:
    stdout: str
    stderr: str
    returncode: int
    seconds: float
    timed_out: bool
    stdout_bytes: int = 0
    stderr_bytes: int = 0
    resource_limited: bool = False
    memory_peak_bytes: int | None = None
    scope_unit: str = ""
    max_process_rss_bytes: int | None = None
    scope_memory_peak_source: str = ""
    scope_memory_peak_missing_reason: str = "unscoped invocation: no cgroup peak collected"
    scope_memory_events: str = ""
    scope_memory_events_source: str = ""
    scope_memory_events_missing_reason: str = "unscoped invocation: no cgroup events collected"
    memory_cgroup: str = ""
    memory_oom_group: str = ""
    max_process_rss_source: str = ""
    max_process_rss_missing_reason: str = "unscoped invocation: process RSS not collected"
    cpu_seconds: float | None = None
    raw_stdout: bytes | None = None
    raw_stderr: bytes | None = None


def _user_scope_running(unit: str) -> bool | None:
    """Return None when the manager cannot confirm the scope's state."""
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", unit,
             "--property=LoadState,ActiveState,SubState"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=1,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    properties = dict(line.split("=", 1) for line in result.stdout.splitlines() if "=" in line)
    if properties.get("LoadState") == "not-found":
        return False
    if result.returncode != 0:
        return None
    # Failed/dead scopes are residue, with no processes left to kill.  In
    # particular, deactivating scopes are still live and need escalation.
    active = properties.get("ActiveState")
    if active in {"inactive", "failed"} and properties.get("SubState") in {"dead", "failed"}:
        return False
    if active:
        return True
    return None


def _stop_user_scope(unit: str) -> None:
    """Best-effort, bounded teardown, including verification and escalation.

    Called from finally blocks and signal handlers: manager failures must not
    mask the campaign's original exception or prevent the remaining cleanup.
    Accept both the stem used by run_systemd_scope and a listed unit name.
    """
    if not unit.endswith(".scope"):
        unit += ".scope"
    problem = "stop returned success"
    try:
        result = subprocess.run(
            ["systemctl", "--user", "stop", unit],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2, check=False,
        )
        if result.returncode != 0:
            problem = f"stop exited {result.returncode}"
    except (OSError, subprocess.SubprocessError) as error:
        problem = f"stop failed: {error}"
    running = _user_scope_running(unit)
    if running is False:
        return
    state = "scope is still running" if running else "scope state could not be verified"
    print(f"scope cleanup: {unit}: {problem}; {state}; escalating to SIGKILL", file=sys.stderr)
    try:
        result = subprocess.run(
            ["systemctl", "--user", "kill", "--signal=SIGKILL", unit],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2, check=False,
        )
        if result.returncode != 0:
            print(f"scope cleanup: {unit}: SIGKILL exited {result.returncode}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"scope cleanup: {unit}: SIGKILL failed: {error}", file=sys.stderr)
    running = _user_scope_running(unit)
    outcome = {
        False: "scope is no longer running",
        True: "WARNING: scope is still running after SIGKILL",
        None: "WARNING: could not verify scope teardown after SIGKILL",
    }[running]
    print(f"scope cleanup: {unit}: {outcome}", file=sys.stderr)


CAMPAIGN_SCOPE_GUARD_ENV = "ACACIA_CAMPAIGN_SCOPE_GUARD"


@dataclass(frozen=True)
class AcaciaScope:
    unit: str
    active: str
    sub: str

    @property
    def state(self) -> str:
        return "failed" if self.active == "failed" else "running"


def _clean_acacia_scope(scope: AcaciaScope, name: str) -> None:
    if scope.state == "running":
        print(f"{name}: found surviving running scope {scope.unit} "
              f"({scope.active}/{scope.sub}); stopping", file=sys.stderr)
        _stop_user_scope(scope.unit)
        return
    print(f"{name}: resetting failed scope residue {scope.unit}", file=sys.stderr)
    try:
        result = subprocess.run(
            ["systemctl", "--user", "reset-failed", scope.unit],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            timeout=2, check=False,
        )
        if result.returncode != 0:
            print(f"{name}: reset-failed {scope.unit} exited {result.returncode}", file=sys.stderr)
    except (OSError, subprocess.SubprocessError) as error:
        print(f"{name}: reset-failed {scope.unit} failed: {error}", file=sys.stderr)


def sweep_acacia_scopes(*, stop: bool = False, name: str = "scope sweep") -> list[AcaciaScope]:
    """List running/failed user acacia-* scopes, optionally cleaning them up.

    Return the discovered scopes (the attempted actions in stop mode).  Dead,
    inactive units and malformed rows are ignored.  An unavailable user
    manager is treated as an empty listing so non-systemd drivers still work.
    """
    try:
        result = subprocess.run(
            ["systemctl", "--user", "list-units", "--type=scope", "--all",
             "--plain", "--no-legend", "acacia-*"],
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, timeout=2, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    if result.returncode != 0:
        return []
    scopes = []
    for line in result.stdout.splitlines():
        fields = line.split()
        if len(fields) < 4:
            continue
        unit, _load, active, sub = fields[:4]
        if not (unit.startswith("acacia-") and unit.endswith(".scope")):
            continue
        if active not in {"active", "activating", "deactivating", "reloading", "refreshing", "failed"}:
            continue
        scope = AcaciaScope(unit, active, sub)
        scopes.append(scope)
        if stop:
            _clean_acacia_scope(scope, name)
    return scopes


def check_campaign_scopes(name: str, *, allow_strays: bool = False, scopes=None) -> bool:
    """Report/reset failed residue and refuse contention unless explicitly allowed.

    A caller that has already listed the scopes passes them in, so the check
    and whatever it does next agree on one observation.
    """
    if scopes is None:
        scopes = sweep_acacia_scopes()
    running = [scope for scope in scopes if scope.state == "running"]
    for scope in scopes:
        if scope.state == "failed":
            _clean_acacia_scope(scope, name)
    if not running:
        return True
    for scope in running:
        print(f"{name}: running scope {scope.unit} ({scope.active}/{scope.sub})", file=sys.stderr)
    if allow_strays:
        print(f"{name}: continuing with ACACIA_ALLOW_STRAY_SCOPES=1; "
              "measurements may be under contention", file=sys.stderr)
        return True
    print(f"{name}: refusing to start with running acacia-* scopes. "
          "Clear them with `python3 benchmarking/sweep-acacia-scopes.py --stop`, "
          "or deliberately override with ACACIA_ALLOW_STRAY_SCOPES=1.", file=sys.stderr)
    return False


# Invariant: campaign scope lifecycle checks do not depend on marker files.
@contextmanager
def campaign_scope_guard(name: str):
    """Check campaign isolation on entry and report/clean survivors on exit.

    The marker is inherited by subprocess campaigns; only the outer owner
    checks and sweeps.  It is distinct from ACACIA_OUTER_CGROUP, which controls
    solver resource limits, and is restored even on exception or SystemExit.
    """
    if os.environ.get(CAMPAIGN_SCOPE_GUARD_ENV):
        yield
        return
    entry_scopes = sweep_acacia_scopes()
    if not check_campaign_scopes(
        name,
        allow_strays=os.environ.get("ACACIA_ALLOW_STRAY_SCOPES") == "1",
        scopes=entry_scopes,
    ):
        raise SystemExit(1)
    # The question this guard exists to ask is "did anything *I* started
    # outlive me?".  Anything already running is somebody else's -- only
    # reachable with the stray override -- and stopping a concurrent
    # campaign's solver would be a worse bug than the one being fixed.
    inherited = {scope.unit for scope in entry_scopes if scope.state == "running"}
    previous = os.environ.get(CAMPAIGN_SCOPE_GUARD_ENV)
    os.environ[CAMPAIGN_SCOPE_GUARD_ENV] = f"{name}:{os.getpid()}"
    try:
        yield
    finally:
        try:
            survivors = [
                scope for scope in sweep_acacia_scopes()
                if scope.unit not in inherited
            ]
            for scope in survivors:
                _clean_acacia_scope(scope, f"{name} exit")
            if survivors:
                # Reported, not cleaned silently: something surviving the
                # campaign IS the finding.
                print(f"{name} exit: cleaned up {len(survivors)} scope(s) that "
                      "outlived this campaign", file=sys.stderr)
        finally:
            if previous is None:
                os.environ.pop(CAMPAIGN_SCOPE_GUARD_ENV, None)
            else:
                os.environ[CAMPAIGN_SCOPE_GUARD_ENV] = previous


def signal_process_group(pid: int, sig: int) -> bool:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return False
    return True


def _terminate_process_group(proc: subprocess.Popen, grace: float = 2.0) -> None:
    """Terminate a still-running process group, escalating after a short grace period."""
    if not signal_process_group(proc.pid, signal.SIGTERM):
        return
    deadline = time.monotonic() + grace
    while time.monotonic() < deadline:
        proc.poll()
        if not signal_process_group(proc.pid, 0):
            return
        time.sleep(0.05)
    if signal_process_group(proc.pid, signal.SIGKILL) and proc.poll() is None:
        proc.wait()


def run_process_group(
    cmd: list[str],
    timeout: float,
    env: dict[str, str] | None = None,
    capture_filter: Callable[[str], bool] | None = None,
    capture_consumer: Callable[[str], None] | None = None,
    timeout_handler: Callable[[], None] | None = None,
    *,
    capture_bytes: bool = False,
    pending_signal: Callable[[], int | None] | None = None,
    stop_scope: Callable[[], None] | None = None,
) -> RunResult:
    """Run cmd in a new process group. A timeout handler starts cleanup and returns."""
    started = time.monotonic()
    unfiltered = capture_filter is None and capture_consumer is None
    capture_bytes = capture_bytes and unfiltered
    proc = subprocess.Popen(
        cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        bufsize=0,
        env=env,
        start_new_session=True,
    )

    stop_reading = threading.Event()
    consumer_lock = threading.Lock()
    captured = [None, None]

    def drain(pipe, index):
        with pipe, selectors.DefaultSelector() as selector:
            selector.register(pipe, selectors.EVENT_READ)

            class CapturePipe(io.RawIOBase):
                def readable(self):
                    return True

                def readinto(self, buffer):
                    # Check for cutoff even when a surviving process holds the pipe open.
                    while not stop_reading.is_set():
                        if selector.select(0.1):
                            return pipe.readinto(buffer)
                    return 0

            buffer = io.BufferedReader(CapturePipe())
            with (buffer if capture_bytes else io.TextIOWrapper(buffer)) as stream:
                if unfiltered:
                    output = stream.read()
                    captured[index] = output, len(output if capture_bytes else output.encode())
                    return
                retained = []
                size = 0
                for line in stream:
                    if stop_reading.is_set():
                        break
                    size += len(line)
                    if capture_consumer is not None:
                        with consumer_lock:
                            if not stop_reading.is_set():
                                capture_consumer(line)
                    elif capture_filter(line):
                        retained.append(line)
                captured[index] = "".join(retained), size

    readers = []

    def join_readers(deadline):
        for reader in readers:
            reader.join(max(0, deadline - time.monotonic()))
        return not any(reader.is_alive() for reader in readers)

    def wait(interval):
        deadline = time.monotonic() + interval
        if not join_readers(deadline):
            return False
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return False
        return True

    timed_out = drained = False
    try:
        for index, pipe in enumerate((proc.stdout, proc.stderr)):
            reader = threading.Thread(target=drain, args=(pipe, index), daemon=True)
            reader.start()
            readers.append(reader)
        deadline = time.monotonic() + timeout
        # A scoped signal records intent until the launcher and readers are ready.
        while pending_signal is None or pending_signal() is None:
            remaining = max(0, deadline - time.monotonic())
            interval = remaining if pending_signal is None else min(remaining, 0.1)
            drained = wait(interval)
            if drained or interval == remaining:
                break
        if not drained:
            timed_out = pending_signal is None or pending_signal() is None
            if timeout_handler is not None:
                timeout_handler()
                drained = wait(3)
            if not drained:
                if stop_scope is not None:
                    # Both readers stay active while the manager stops the scope.
                    stop_scope()
                    wait(2)
                else:
                    signal_process_group(proc.pid, signal.SIGTERM)
                    if not wait(2):
                        signal_process_group(proc.pid, signal.SIGKILL)
                        wait(2)
    finally:
        stop_reading.set()
        joined = join_readers(time.monotonic() + 1)
        seconds = time.monotonic() - started
        # A successful group leader may still have forked descendants.  Probe
        # the process group even after normal completion so the driver never
        # leaves those children behind.
        _terminate_process_group(proc)

    failed = not joined or None in captured
    returncode = proc.returncode
    if failed or returncode is None:
        returncode = 125
    timed_out = timed_out and not failed
    empty = (b"" if capture_bytes else "", 0)
    (stdout, stdout_bytes), (stderr, stderr_bytes) = (value or empty for value in captured)
    raw_stdout = raw_stderr = None
    if capture_bytes:
        raw_stdout, raw_stderr = stdout, stderr
        stdout = stdout.decode("utf-8", errors="replace")
        stderr = stderr.decode("utf-8", errors="replace")
    return RunResult(
        stdout, stderr, 124 if timed_out else returncode, seconds, timed_out,
        stdout_bytes, stderr_bytes, raw_stdout=raw_stdout, raw_stderr=raw_stderr,
    )


def user_manager_controllers(uid: int | None = None) -> set[str] | None:
    """Return the cgroup controllers delegated to this user's systemd manager.

    `None` means the answer could not be read, which is not the same as an
    empty set: callers that need a controller should refuse on either.
    """
    uid = os.getuid() if uid is None else uid
    path = pathlib.Path(
        f"/sys/fs/cgroup/user.slice/user-{uid}.slice/user@{uid}.service/cgroup.controllers"
    )
    try:
        return set(path.read_text(encoding="utf-8").split())
    except OSError:
        return None


class ScopeConstraintError(RuntimeError):
    """A scope property was requested that this systemd cannot enforce."""


def run_systemd_scope(
    cmd: list[str],
    timeout: float,
    memory_max: str,
    memory_swap_max: str = "0",
    env: dict[str, str] | None = None,
    unit_prefix: str = "acacia-bench",
    capture_filter: Callable[[str], bool] | None = None,
    capture_consumer: Callable[[str], None] | None = None,
    allowed_cpus: str | None = None,
    cpu_quota: str | None = None,
    scope_env: Mapping[str, str] | None = None,
    oom_group: bool = False,
    scratch_root: pathlib.Path | None = None,
    capture_bytes: bool = False,
) -> RunResult:
    """Run one workload in a fresh limited cgroup with an external observer.

    A small lifecycle owner in a sibling cgroup holds the delegated scope
    alive, including after group OOM. The driver reads the workload's v2 files
    before acknowledging deletion. Timeout first requests parent-only TERM
    with a global 500 ms cleanup allowance, then kills the invocation cgroup.
    CPU budgets still apply to the whole scope; seconds includes teardown.
    """
    from scope_memory import MemoryObserver, request_cancel

    if not unit_prefix.startswith("acacia-"):
        raise ValueError("unit_prefix must start with 'acacia-' so campaign sweeps can find it")
    if sys.platform != "linux":
        result = run_process_group(cmd, timeout, env, capture_filter, capture_consumer,
                                   capture_bytes=capture_bytes)
        return replace(result,
                       scope_memory_peak_missing_reason="unsupported: cgroup v2 requires Linux",
                       scope_memory_events_missing_reason="unsupported: cgroup v2 requires Linux",
                       max_process_rss_missing_reason="unsupported: Linux wait4 collector")
    if allowed_cpus is not None:
        controllers = user_manager_controllers()
        if controllers is None or "cpuset" not in controllers:
            found = "unreadable" if controllers is None else " ".join(sorted(controllers))
            raise ScopeConstraintError(
                f"allowed_cpus={allowed_cpus!r} cannot be enforced: the user systemd "
                f"manager's delegated controllers are [{found}], without cpuset, so "
                "AllowedCPUs would be silently ignored. Use cpu_quota for a fixed CPU "
                "budget, or delegate cpuset to user@.service.")
    unit = f"{unit_prefix}-{os.getpid()}-{uuid.uuid4().hex[:12]}"
    scoped_cmd = ["systemd-run", "--user", "--scope", "--quiet", f"--unit={unit}",
                  "--property=KillMode=control-group", "--property=Delegate=yes",
                  "--property=MemoryMax=infinity", "--property=MemorySwapMax=infinity"]
    if allowed_cpus is not None:
        scoped_cmd.append(f"--property=AllowedCPUs={allowed_cpus}")
    if cpu_quota is not None:
        scoped_cmd.append(f"--property=CPUQuota={cpu_quota}")
    if scope_env is not None:
        scoped_cmd.extend(f"--setenv={name}={value}" for name, value in sorted(scope_env.items()))
    scratch = scratch_root or ROOT / "build_scratch" / "scope-memory"
    scratch.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=unit + "-", dir=scratch) as raw_state:
        state = pathlib.Path(raw_state)
        scoped_cmd += [sys.executable, str(ROOT / "benchmarking/scope_memory.py"),
                       "--state", str(state), "--memory-max", memory_max,
                       "--swap-max", memory_swap_max,
                       *(["--oom-group"] if oom_group else []), "--", *cmd]
        observer = MemoryObserver(state)
        previous_handlers = {}
        interrupted = None
        stopped = False

        def stop_scope():
            nonlocal stopped
            if not stopped:
                stopped = True
                _stop_user_scope(unit)

        if threading.current_thread() is threading.main_thread():
            def cleanup_on_signal(signum, frame):
                nonlocal interrupted
                if interrupted is None:
                    interrupted = signum
            for handled in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
                previous_handlers[handled] = signal.getsignal(handled)
                signal.signal(handled, cleanup_on_signal)
        try:
            run = run_process_group(scoped_cmd, timeout, env, capture_filter,
                                    capture_consumer, timeout_handler=lambda: request_cancel(state),
                                    capture_bytes=capture_bytes,
                                    pending_signal=(lambda: interrupted) if previous_handlers else None,
                                    stop_scope=stop_scope)
            observer.finished.wait(1)
            snapshot = dict(observer.snapshot)
            workload = snapshot.pop("workload_returncode", None)
            returncode = run.returncode
            if not run.timed_out and workload is not None:
                if returncode == (workload if workload >= 0 else 128 - workload):
                    returncode = workload
                elif returncode in (0, 1):
                    returncode = 125
            events = json.loads(snapshot.get("scope_memory_events") or "{}")
            limited = bool(events.get("oom_kill", 0)) and returncode != 0
            return replace(run, returncode=returncode, scope_unit=f"{unit}.scope", **snapshot,
                           resource_limited=limited and not run.timed_out)
        finally:
            # The observer has read before ack/normal deletion or timeout stop.
            # If the owner failed to publish, leave explicit missing reasons.
            if not stopped and not observer.finished.is_set():
                observer.cancel()
            observer.close()
            stop_scope()
            for handled, previous in previous_handlers.items():
                signal.signal(handled, previous)
            if interrupted is not None:
                raise SystemExit(128 + interrupted)


#: The two verdicts that count as an answer. Every other outcome -- a timeout,
#: a resource limit, UNKNOWN, an error -- is a non-answer, and PAR-2 charges it.
SOLVED = frozenset({"REALIZABLE", "UNREALIZABLE"})


def runtime_manifest_path(output):
    return output.with_name(f"{output.stem}-runtime.sha256.json")


def load_runtime_manifest(output):
    try:
        manifest = json.loads(runtime_manifest_path(output).read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(manifest, dict):
        raise ValueError(f"{output}: invalid series manifest")
    return manifest


def observation_matches_series(row, manifest):
    digest = row.get("series_digest")
    inputs = manifest.get("inputs")
    return (manifest.get("matches") is True
            and digest == manifest.get("series_digest")
            and isinstance(inputs, dict)
            and all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value)
                    for value in (digest, manifest.get("backend_sha256"),
                                  inputs.get(row.get("tlsf_file")))))


def clean_observation(row, manifest):
    """Require a decisive stdout verdict and successful execution with clean scope evidence."""
    from scope_memory import clean_memory_events, recorded_memory_events

    result = row["result"]
    events = row.get("scope_memory_events")
    stdout_bytes = row.get("stdout_bytes", "")
    return (observation_matches_series(row, manifest)
            and result in SOLVED and row.get("reported_verdict") == result
            and stdout_bytes.isdecimal() and bool(stdout_bytes.strip("0"))
            and row.get("exit_code") == str(TOOL_EXIT_CODES["acacia"][result])
            and row.get("timed_out") == "false" and not row.get("resource_reason")
            and (not (row.get("scope_unit") or row.get("memory_cgroup") or events)
                 or (not row.get("scope_memory_events_missing_reason")
                     and clean_memory_events(recorded_memory_events(events)))))


def par2(solved_seconds: float, unsolved: int, timeout: float) -> float:
    """PAR-2: measured time for the instances that answered, and twice the cap
    charged for every instance that did not.

    Callers classify their own rows -- what counts as an answer differs between
    the Meson testlog and the campaign CSVs, and that judgement belongs with
    the reader of each format. What must not differ is the arithmetic, which
    used to be written out at four call sites.
    """
    return solved_seconds + 2.0 * timeout * unsolved


def verdict_from_output(text: str | None, *, on_conflict: str = "last") -> str | None:
    """Parse bare or utils::vout-prefixed verdicts. Return None on a conflict by default."""
    if not text:
        return None
    matches = VERDICT_RE.findall(text)
    verdicts = set(matches)
    if len(verdicts) > 1:
        if on_conflict == "raise":
            raise ValueError(f"conflicting printed verdicts: {sorted(verdicts)}")
        return None
    return matches[-1] if matches else None


def parse_acacia_result(stdout_stderr: str) -> str:
    verdict = verdict_from_output(stdout_stderr)
    if verdict is not None:
        return verdict
    if re.search(r"^\s*TIMEOUT\s*$", stdout_stderr, re.MULTILINE | re.IGNORECASE):
        # Preserve classify_run mapping this to ERROR: TOOL_EXIT_CODES has no TIMEOUT key.
        return "TIMEOUT"
    return "UNKNOWN"


# Vocabulary of run-subset.py CSVs and the cactus reporting view. Coverage
# exports normalize failure subtypes to this view without reclassifying runs.
CACTUS_SOLVED_RESULTS = frozenset(("REALIZABLE", "UNREALIZABLE"))
CACTUS_NON_SOLVED_RESULTS = (
    "TIMEOUT", "RESOURCE_LIMIT", "UNKNOWN", "ERROR", "SYFCO-FAIL",
)


def classify_run(run: RunResult, tool: str = "acacia", *, cav_front: bool = False) -> str:
    """Classify a bounded tool run, requiring output/exit-code agreement."""
    try:
        expected_exit = TOOL_EXIT_CODES[tool]
    except KeyError:
        raise ValueError(f"unknown tool: {tool!r}") from None
    if run.timed_out:
        return "TIMEOUT"
    if run.resource_limited:
        return "RESOURCE_LIMIT"
    if cav_front:
        from scope_memory import clean_memory_events, positive_oom, recorded_memory_events

        events = recorded_memory_events(run.scope_memory_events)
        if positive_oom(events):
            return "RESOURCE_LIMIT"
    # Join rather than concatenate: a stdout without its trailing newline would
    # otherwise fuse its last line onto the first line of stderr, and the verdict
    # parse is line-anchored.
    output = "\n".join((run.stdout, run.stderr))
    result = parse_acacia_result(run.stdout if cav_front else output)
    if cav_front and result in SOLVED:
        if verdict_from_output(output) != result or CAV_FAILURE_RE.search(output):
            return "ERROR"
        if (run.returncode == expected_exit[result]
                and (run.scope_unit or run.memory_cgroup or run.scope_memory_events)
                and (run.scope_memory_events_missing_reason or not clean_memory_events(events))):
            return "UNKNOWN"
    if run.returncode == expected_exit.get(result):
        return result
    return "ERROR"


def classify_acacia_run(run: RunResult) -> str:
    return classify_run(run, "acacia")


def build_pair_command(tool, binary, ltl, ins, outs, semantics=None):
    """Return the argv for one tool on one .ltl/.part pair."""
    if tool == "acacia":
        return [binary, "-F", ltl, "-i", ins, "-o", outs]
    if tool == "acacia1x":
        return [binary, "-c", "BOTH", "-F", ltl, "--ins", ins, "--outs", outs]
    if tool == "ltlsynt":
        cmd = [binary, "--realizability", "-F", ltl, f"--ins={ins}", f"--outs={outs}"]
        if semantics is not None:
            cmd.append(f"--semantics={semantics}")
        return cmd
    raise ValueError(f"unknown tool: {tool}")


def read_part(path: str | pathlib.Path, *, strict: bool = False) -> tuple[str, str]:
    """Read a .part file, requiring both exact declarations in strict mode."""
    inputs: list[str] = []
    outputs: list[str] = []
    target: list[str] | None = None
    seen = set()
    for raw in pathlib.Path(path).read_text().splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line:
            continue
        if strict and line.startswith("."):
            directive = line.split(maxsplit=1)[0]
            if directive not in (".inputs", ".outputs") or directive in seen:
                raise ValueError(f"invalid partition declaration: {directive}")
            seen.add(directive)
        lower = line.lower()
        if lower.startswith(".inputs"):
            target = inputs
            line = line[len(".inputs") :].strip()
        elif lower.startswith(".outputs"):
            target = outputs
            line = line[len(".outputs") :].strip()
        if target is None:
            continue
        target.extend(p for p in line.replace(",", " ").split() if p)
    if strict and len(seen) != 2:
        raise ValueError("partition requires one .inputs and one .outputs declaration")
    return ",".join(inputs), ",".join(outputs)


def load_meson_jsonl(path: str | pathlib.Path) -> list[dict]:
    rows: list[dict] = []
    with pathlib.Path(path).open() as handle:
        for line in handle:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def realizability_from_output(text: str | None) -> str | None:
    return verdict_from_output(text)


def write_csv(path: str | pathlib.Path, rows: list[dict], fieldnames: list[str]) -> None:
    with pathlib.Path(path).open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


# --- Opt-in phase records (ACACIA_PHASE_RECORDS) -----------------------------
#
# The solver's writer process appends one JSON object per line to <pid>.jsonl
# below the directory the coverage runner creates for each run (see
# src/phase_records.hh).  Every producer process ends with a record_summary
# event when it exits normally; a process killed by the race winner, the
# runner's timeout or the OOM killer has none.  Declines are encoded as:
#   lift_decline_<stage>     the lifting arm's final tlsf-tools stage
#   reduce_decline_<stage>   the direct GR(1) arm's reduction stage
#   budget_decline           a construction-budget stop, with a "stage" field
# None of these carries the tlsf-tools status: a deadline expiry is recorded
# under whatever stage was running when the clock check fired, so a stage name
# alone cannot show that a decline was, or was not, caused by the deadline.

#: Fields that measure time or memory rather than work or decisions.
PHASE_VOLATILE_FIELDS = frozenset({
    "wall_ns", "cpu_ns", "elapsed_ns", "rss_kb", "peak_rss_kb",
    "peak_rss_bytes", "mallinfo2",
})
PHASE_DECLINE_PREFIXES = ("lift_decline_", "reduce_decline_")


# The P0 plan chain describes boundaries, not algorithmic outcomes. Native route
# intervals may contain nested work; mapping them never invents a completed query.
PLAN_STAGES = {
    "simplification": "pre-translation checks", "direct-checks": "pre-translation checks",
    "restriction_prepass": "pre-translation checks",
    "restriction_input": "pre-translation checks", "restriction_output": "pre-translation checks",
    "startup": "pre-translation checks", "dispatch": "pre-translation checks",
    "child_startup": "pre-translation checks", "decomposition": "pre-translation checks",
    "pre-pass": "pre-translation checks", "rewrite": "rewrite",
    "translation-event-univ": "rewrite", "translation": "translator/postprocessing",
    "translation-lowering": "translator/postprocessing", "input-push": "input push",
    "input-push-lowering": "input push", "preprocessing": "preprocessing/Booleanization",
    "booleanization": "preprocessing/Booleanization",
    "io-preparation": "IO/action construction", "io-decoding": "IO/action construction",
    "action-construction": "IO/action construction", "picker-preparation": "IO/action construction",
    "trusted_prepare": "IO/action construction", "prepare": "IO/action construction",
    "seed_discovery": "IO/action construction", "target_reductions": "IO/action construction",
    "seed_cache": "IO/action construction", "R": "IO/action construction",
    "search": "K-search", "k-attempt": "K-search", "direct": "K-search",
    "direct_solve": "K-search", "search_error": "K-search", "original_game": "K-search",
    "seed_REAL": "K-search",
    "seed_UNREAL": "K-search", "combined_call": "K-search", "obligation": "K-search",
    "verification": "independent verification", "certificate-check": "independent verification",
    "target_check": "independent verification", "final_checks": "independent verification",
    "proof_binding": "independent verification", "check": "independent verification",
    "verified": "parent verdict",
}


def phase_plan_stage(stage, route=""):
    """Map observed stages; decline labels use their recorded active route only."""
    return PLAN_STAGES.get(stage, PLAN_STAGES.get(route, "unknown"))


def phase_record_dir(root, solver_label: str, cap, instance: str, run_index) -> pathlib.Path:
    """The per-run directory run-syntcomp26-coverage.py gives ACACIA_PHASE_RECORDS."""
    safe_label = re.sub(r"[^A-Za-z0-9_.-]", "_", solver_label)
    safe_instance = re.sub(r"[^A-Za-z0-9_.-]", "_", instance)
    return pathlib.Path(root) / safe_label / str(cap) / f"{safe_instance}-{run_index}"


@dataclass(frozen=True)
class PhaseProcess:
    """The records one solver process wrote, in file order."""
    name: str
    events: tuple
    finished: bool
    dropped: int

    @property
    def arms(self) -> frozenset:
        return frozenset(event.get("arm", "") for event in self.events
                         if event.get("phase") != "record_summary")

    def reassembled_events(self) -> tuple:
        """Replace detail fragments with one log at its first packet's position."""
        groups = {}
        for event in self.events:
            if event.get("event") == "decline_detail":
                groups.setdefault(event["detail_id"], []).append(event)
        result = []
        for event in self.events:
            if event.get("event") != "decline_detail":
                result.append(event)
                continue
            packets = groups.pop(event["detail_id"], None)
            if packets is None:
                continue
            first = packets[0]
            offset = 0
            complete = True
            for packet in packets:
                complete &= packet["offset"] == offset and all(
                    packet.get(key) == first.get(key) for key in
                    ("total", "stage", "route", "worker", "worker_pid"))
                offset = packet["offset"] + len(packet["decline_detail"].encode("utf-8"))
            result.append({**{key: value for key, value in first.items()
                              if key not in {"detail_id", "offset"}},
                           "decline_detail": "".join(p["decline_detail"] for p in packets),
                           "complete": complete and offset == first["total"]})
        return tuple(result)

    def decline_details(self) -> list[dict]:
        """Join bounded decline-detail packets, retaining partial logs as incomplete."""
        return [{key: event[key] for key in ("stage", "route", "decline_detail", "complete")}
                for event in self.reassembled_events() if event.get("event") == "decline_detail"]


@dataclass(frozen=True)
class PhaseRecords:
    """All processes' records for one run; empty when the run wrote none."""
    directory: pathlib.Path
    processes: tuple

    @property
    def dropped(self) -> int:
        return sum(process.dropped for process in self.processes)

    def arms(self) -> list[str]:
        return sorted({arm for process in self.processes for arm in process.arms})

    def arm_processes(self, arm: str) -> list[PhaseProcess]:
        return [process for process in self.processes if arm in process.arms]

    def arm_finished(self, arm: str) -> bool:
        processes = self.arm_processes(arm)
        return bool(processes) and all(process.finished for process in processes)

    def declines(self) -> list[tuple[str, str, str]]:
        """(arm, kind, stage) for every recorded decline, in record order."""
        found = []
        for process in self.processes:
            for event in process.events:
                phase = str(event.get("phase", ""))
                arm = str(event.get("arm", ""))
                if phase == "budget_decline":
                    found.append((arm, "budget_decline", str(event.get("stage", ""))))
                    continue
                for prefix in PHASE_DECLINE_PREFIXES:
                    if phase.startswith(prefix):
                        found.append((arm, prefix.rstrip("_"), phase[len(prefix):]))
        return found

    def worker_events(self) -> dict[str, list[dict]]:
        """Join physical workers, including native summaries lacking inline PIDs.

        Native summary identity comes from the emitting PID file and the explicit
        arm. Parent annotations already carry the supervised PID. Raw records stay
        unchanged for transport validation before canonical comparisons reassemble logs.
        """
        workers = {}
        for process in self.processes:
            for event in process.events:
                pid = event.get("worker_pid")
                if pid is None and str(event.get("arm", "")).startswith(
                        ("both:gr1", "real:gr1", "unreal:gr1", "real:param-lift", "both:obligation")):
                    if event.get("phase") != "record_summary" and process.name[:-6].isdigit():
                        pid = int(process.name[:-6])
                if pid is not None and int(pid) > 0:
                    workers.setdefault(str(pid), []).append({**event, "worker_pid": pid})
        for events in workers.values():
            events.sort(key=lambda e: (e.get("mono_ns", 0), e.get("seq", 0)))
        return workers

    def canonical(self, arm: str, volatile=PHASE_VOLATILE_FIELDS) -> tuple:
        """Order-independent, time-free content of one arm's records.

        Each process contributes its reassembled event sequence with volatile fields and
        the drop counter removed; processes are sorted, because PIDs (and
        hence file names and order) differ between runs.
        """
        sequences = []
        for process in self.arm_processes(arm):
            events = process.reassembled_events()
            if any(e.get("event") == "decline_detail" and not e["complete"] for e in events):
                raise ValueError(f"{self.directory}: {process.name}: incomplete decline_detail log")
            sequences.append(tuple(
                json.dumps({key: value for key, value in event.items()
                            if key not in volatile and key != "dropped_records"},
                           sort_keys=True)
                for event in events))
        return tuple(sorted(sequences))


def load_phase_records(directory) -> PhaseRecords:
    """Read pipe <pid>.jsonl and durable <pid>-final.jsonl files for one run.

    Preserve filenames: durable records bypass the pipe writer's delivery count.
    A missing directory yields no processes; malformed JSON raises ValueError,
    because a torn record cannot establish what the run decided.
    """
    directory = pathlib.Path(directory)
    processes = []
    if directory.is_dir():
        for path in sorted(directory.glob("*.jsonl")):
            events = []
            for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if not line.strip():
                    continue
                try:
                    event = json.loads(line)
                except json.JSONDecodeError as error:
                    raise ValueError(f"{path}:{number}: malformed phase record") from error
                if not isinstance(event, dict):
                    raise ValueError(f"{path}:{number}: phase record is not an object")
                events.append(event)
            summaries = [event for event in events if event.get("phase") == "record_summary"]
            dropped = max([sum(int(event.get("dropped_records") or 0) for event in summaries),
                           *(int(event.get("dropped_records") or 0) for event in events)])
            processes.append(PhaseProcess(path.name, tuple(events), bool(summaries), dropped))
    return PhaseRecords(directory, tuple(processes))


# --- Host-condition sampling (§9.1) ------------------------------------------
#
# A Python port of the per-arm campaign's thermal sampler: the same eight
# leading columns, so the shared thermal metrics and coverage readers read the
# output unchanged, plus mean CPU clock and swap in use.  Times are UTC.

SAMPLE_COLUMNS = ["time", "pkg_c", "load1", "mem_avail_mib", "pkg_throttle",
                  "core_throttle_sum", "leg", "rows", "cpu_mhz_mean", "swap_used_mib"]


def _read_text(path: pathlib.Path) -> str | None:
    try:
        return path.read_text(encoding="utf-8").strip()
    except OSError:
        return None


def read_host_sample(sys_root="/sys", proc_root="/proc") -> dict[str, str]:
    """One reading of package temperature, load, memory, throttling and clock.

    Every field is best effort: an unreadable source leaves an empty cell
    rather than a guess, and nothing here starts a subprocess.
    """
    sys_root, proc_root = pathlib.Path(sys_root), pathlib.Path(proc_root)
    sample = dict.fromkeys(SAMPLE_COLUMNS, "")
    for hwmon in sorted((sys_root / "class/hwmon").glob("hwmon*")):
        for label in sorted(hwmon.glob("temp*_label")):
            if _read_text(label) == "Package id 0":
                value = _read_text(hwmon / label.name.replace("_label", "_input"))
                if value and value.lstrip("-").isdigit():
                    sample["pkg_c"] = f"{int(value) / 1000:.1f}"
                break
        if sample["pkg_c"]:
            break
    loadavg = _read_text(proc_root / "loadavg")
    if loadavg:
        sample["load1"] = loadavg.split()[0]
    meminfo = {}
    for line in (_read_text(proc_root / "meminfo") or "").splitlines():
        name, _, rest = line.partition(":")
        fields = rest.split()
        if fields and fields[0].isdigit():
            meminfo[name] = int(fields[0])
    if "MemAvailable" in meminfo:
        sample["mem_avail_mib"] = str(meminfo["MemAvailable"] // 1024)
    if "SwapTotal" in meminfo and "SwapFree" in meminfo:
        sample["swap_used_mib"] = str((meminfo["SwapTotal"] - meminfo["SwapFree"]) // 1024)
    cpus = sorted((sys_root / "devices/system/cpu").glob("cpu[0-9]*"))
    package = _read_text(sys_root / "devices/system/cpu/cpu0/thermal_throttle/package_throttle_count")
    if package and package.isdigit():
        sample["pkg_throttle"] = package
    core_counts = [_read_text(cpu / "thermal_throttle/core_throttle_count") for cpu in cpus]
    core_counts = [int(value) for value in core_counts if value and value.isdigit()]
    if core_counts:
        sample["core_throttle_sum"] = str(sum(core_counts))
    clocks = [_read_text(cpu / "cpufreq/scaling_cur_freq") for cpu in cpus]
    clocks = [int(value) for value in clocks if value and value.isdigit()]
    if clocks:
        sample["cpu_mhz_mean"] = f"{sum(clocks) / len(clocks) / 1000:.0f}"
    return sample


def count_data_rows(path) -> str:
    """Rows written so far to a header-first TSV, or empty if it is absent."""
    try:
        with pathlib.Path(path).open(encoding="utf-8") as stream:
            return str(max(0, sum(1 for _ in stream) - 1))
    except OSError:
        return ""


class HostSampler:
    """Append a host sample every `interval` seconds while a campaign runs.

    The current leg label and its output file are set by the driver; the row
    count lets a reader place each sample within the leg.
    """

    def __init__(self, output, interval: float = 30.0, reader=read_host_sample,
                 clock=None):
        self.output = pathlib.Path(output)
        self.interval = interval
        self.reader = reader
        self.clock = clock or (lambda: time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()))
        self._leg = ""
        self._rows_path = None
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None

    def set_leg(self, label: str, rows_path=None) -> None:
        with self._lock:
            self._leg = label
            self._rows_path = rows_path

    def sample_once(self) -> dict[str, str]:
        with self._lock:
            leg, rows_path = self._leg, self._rows_path
        row = self.reader()
        row.update(time=self.clock(), leg=leg,
                   rows=count_data_rows(rows_path) if rows_path else "")
        self.output.parent.mkdir(parents=True, exist_ok=True)
        new = not self.output.exists() or self.output.stat().st_size == 0
        with self.output.open("a", encoding="utf-8", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=SAMPLE_COLUMNS, delimiter="\t",
                                    lineterminator="\n", extrasaction="ignore")
            if new:
                writer.writeheader()
            writer.writerow(row)
        return row

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                self.sample_once()
            except OSError as error:
                print(f"host sampler: {error}", file=sys.stderr)
            self._stop.wait(self.interval)

    def __enter__(self):
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="host-sampler", daemon=True)
        self._thread.start()
        return self

    def __exit__(self, *exc) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
        try:
            self.sample_once()
        except OSError:
            pass

thermal_ARM_NAMES = ("real:small:backward", "real:small:forward",
             "unreal:formula:spot-guarded-sparse", "unreal:automaton:forward",
             "real:gr1:oxidd", "unreal:gr1:oxidd", "real:param-lift:oxidd")


thermal_CAP = 60


thermal_TOTAL = 1524


thermal_SOLVED = {"REALIZABLE", "UNREALIZABLE"}


def thermal_metrics(rows: list[dict]) -> tuple[float, float, int]:
    temperatures = [float(r["pkg_c"]) for r in rows if r["pkg_c"]]
    memory = [int(r["mem_avail_mib"]) for r in rows if r["mem_avail_mib"]]
    events, seconds = 0, 0.0
    for prev, curr in zip(rows, rows[1:]):
        gap = (dt.datetime.fromisoformat(curr["time"]) - dt.datetime.fromisoformat(prev["time"])).total_seconds()
        delta = int(curr["pkg_throttle"]) - int(prev["pkg_throttle"])
        if 0 < gap <= 120 and delta >= 0:
            events += delta
            seconds += gap
    return (statistics.median(temperatures) if temperatures else float("nan"),
            events/seconds if seconds else float("nan"),
            min(memory) if memory else -1)


def thermal_read_results(path: pathlib.Path, cap: int) -> dict[str, dict[str, str]]:
    with path.open(newline="") as stream:
        rows = list(csv.DictReader(stream))
    if (len(rows) != thermal_TOTAL or len({row["instance"] for row in rows}) != thermal_TOTAL or
            any(row["result"] in thermal_SOLVED and not 0 <= float(row["seconds"]) <= cap for row in rows)):
        raise ValueError(f"{path}: expected {thermal_TOTAL} distinct rows with solved times within {cap} s")
    return {row["instance"]: row for row in rows}



def thermal_coverage(rows: list[dict]) -> float:
    """Fraction of corpus row progress spanned by monitor samples."""
    positions = [int(row["rows"]) for row in rows if row["rows"].isdigit()]
    return (max(positions) - min(positions) + 1) / thermal_TOTAL if positions else 0.0


def thermal_noise_by_instance(first: pathlib.Path, second: pathlib.Path, ids: list[str]) -> dict[str, float]:
    """Absolute difference in each instance's 60 s PAR-2 contribution between B epochs."""
    a, b = thermal_read_results(first, thermal_CAP), thermal_read_results(second, thermal_CAP)
    if set(a) != set(ids) or set(b) != set(ids):
        raise ValueError("B epochs must contain exactly the selected original instance IDs")
    def contribution(row: dict[str, str]) -> float:
        return float(row["seconds"]) if row["result"] in thermal_SOLVED else 2 * thermal_CAP
    return {name: abs(contribution(a[name]) - contribution(b[name])) for name in ids}


def thermal_selection_relevant(legs: dict, ids: list[str], ranked: dict,
                       noise: dict[str, float]) -> dict[str, dict[str, set[str]]]:
    """Union candidate reasons over the three leading subsets of each size."""
    selected = {arm: {} for arm in thermal_ARM_NAMES}
    for size in (4, 5):
        for _, _, subset, _, _ in ranked[size][:3]:
            for name in ids:
                successes = [(arm, legs[arm][name][1]) for arm in subset
                             if legs[arm][name][0] in thermal_SOLVED]
                fastest = min(successes, key=lambda item: (item[1], subset.index(item[0])))[0] if successes else None
                for arm in subset:
                    result, seconds = legs[arm][name]
                    reasons = set()
                    if result in {"TIMEOUT", "RESOURCE_LIMIT", "ERROR"} and not successes:
                        reasons.add("unsolved-subset-failure")
                    if result in thermal_SOLVED:
                        if .8 * thermal_CAP <= seconds <= thermal_CAP:
                            reasons.add("near-cap")
                        if len(successes) == 1:
                            reasons.add("unique-solve")
                        elif arm == fastest:
                            next_best = min(time for other, time in successes if other != arm)
                            if next_best - seconds > noise[name]:
                                reasons.add("par2-credit")
                    if reasons:
                        selected[arm].setdefault(name, set()).update(reasons)
    return selected
