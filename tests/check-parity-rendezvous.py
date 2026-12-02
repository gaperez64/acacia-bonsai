#!/usr/bin/env python3
"""Exercise selection, export failure, interruption and memory supervision on actual parity proofs."""

import argparse
import ctypes
import json
import os
from pathlib import Path
import resource
import select
import signal
import subprocess
import sys
import tempfile
import time

from moore_aiger_oracle import Aiger, check

RSS_SAMPLING_AVAILABLE = sys.platform.startswith("linux")


class Events:
    def __init__(self, process):
        self.process = process
        self.pending = b""
        self.rows = []

    def wait(self, stage, count=1):
        deadline = time.monotonic() + 20
        while len([row for row in self.rows if row.get("stage") == stage]) < count:
            remaining = deadline - time.monotonic()
            assert remaining > 0 and select.select([self.process.stderr], [], [], remaining)[0], (
                "readiness missing", stage, self.rows)
            chunk = os.read(self.process.stderr.fileno(), 4096)
            assert chunk, ("early exit", self.process.poll(), self.rows)
            self.pending += chunk
            while b"\n" in self.pending:
                line, self.pending = self.pending.split(b"\n", 1)
                if line.startswith(b"{"):
                    self.rows.append(json.loads(line))
        return [row for row in self.rows if row.get("stage") == stage]


def records(directory, *, final=False):
    rows = []
    for path in directory.glob("*.jsonl"):
        *lines, pending = path.read_bytes().split(b"\n")
        if final:
            assert not pending, f"unterminated record in {path}"
        rows.extend(json.loads(line) for line in lines)
    return rows


def wait_stopped(pid):
    deadline = time.monotonic() + 20
    while "\nState:\tT" not in Path(f"/proc/{pid}/status").read_text():
        assert time.monotonic() < deadline, ("worker did not stop", pid)
        select.select([], [], [], .001)


def assert_running(pid):
    assert "\nState:\tT" not in Path(f"/proc/{pid}/status").read_text(), pid


def run(binary, scratch, *, parity_first=True, failure=False, interrupt=False,
        parent_death=False, unreal=False):
    with tempfile.TemporaryDirectory(dir=scratch) as temporary:
        root = Path(temporary)
        target = root / "controller.aag"
        target.write_text("previous controller\n")
        phases = root / "phases"
        phases.mkdir()
        gates = [os.pipe() for _ in range(4)]
        env = dict(os.environ, ACACIA_PHASE_RECORDS=str(phases),
                   ACACIA_TEST_SYNTHESIS_VERDICT_FD=str(gates[0][0]),
                   ACACIA_TEST_SYNTHESIS_PARITY_VERDICT_FD=str(gates[1][0]),
                   ACACIA_TEST_SYNTHESIS_EXPORT_FD=str(gates[2][0]),
                   ACACIA_TEST_SYNTHESIS_GRACE_FD=str(gates[2][0]),
                   ACACIA_TEST_SYNTHESIS_SELECTION_FD=str(gates[3][0]),
                   ACACIA_TEST_SYNTHESIS_FAIL_PID=str(root / "fail-pid"))
        formula = "G (o <-> X i)" if unreal else "G (o <-> i)"
        arms = "both:parity:spot" if unreal else "real:small:backward,both:parity:spot"
        process = subprocess.Popen([binary, "-f", formula, "-i", "i", "-o", "o", "--arms", arms,
                                    "-s", str(target)], env=env,
                                   pass_fds=tuple(read for read, _ in gates),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for read, _ in gates:
            os.close(read)
        writes = [write for _, write in gates]
        workers = []
        try:
            events = Events(process)
            ready = events.wait("synthesis_ready", 1 if unreal else 2)
            workers = [row["pid"] for row in ready]
            assert target.read_text() == "previous controller\n"
            first = 1 if parity_first or unreal else 0
            os.close(writes[first])
            writes[first] = -1
            events.wait("synthesis_proved")
            if not unreal:
                other = 1 - first
                os.close(writes[other])
                writes[other] = -1
                events.wait("synthesis_proved", 2)
            os.close(writes[3])
            writes[3] = -1
            selected, = events.wait("synthesis_selected")
            if not unreal:
                expected, = [row["pid"] for row in ready
                             if row["worker_kind"] == ("parity" if parity_first else "legacy")]
                assert selected["pid"] == expected, (selected, workers)
            assert target.read_text() == "previous controller\n"
            if failure:
                (root / "fail-pid").write_text(str(selected["pid"]))
            if parent_death:
                private, = root.glob(".acacia-private-*")
                partial = private / ("1" if parity_first else "0")
                partial.write_text("partial controller\n")
                process.kill()
            elif interrupt:
                process.send_signal(signal.SIGTERM)
            else:
                os.close(writes[2])
                writes[2] = -1
            stdout, stderr = process.communicate(timeout=20)
            if parent_death:
                assert process.returncode == -signal.SIGKILL
                assert target.read_text() == "previous controller\n"
                for worker in workers:
                    pid, status = os.waitpid(worker, 0)
                    assert pid == worker and os.WIFSIGNALED(status), status
                    assert os.WTERMSIG(status) == signal.SIGKILL, status
                assert private.is_dir() and partial.read_text() == "partial controller\n"
            elif interrupt:
                assert process.returncode == 2 and not stdout, (stdout, stderr)
                assert target.read_text() == "previous controller\n"
            elif unreal:
                assert process.returncode == 1 and stdout == b"UNREALIZABLE\n", (stdout, stderr)
                assert target.read_text() == "previous controller\n"
            else:
                assert process.returncode == 0 and stdout.endswith(b"REALIZABLE\n"), (stdout, stderr)
                oracle = check(Aiger.read(target), 0, lambda state, letter:
                               state if letter["o"] == letter["i"] else None, moore=False)
                assert oracle.valid, oracle
                rows = records(phases, final=True)
                winner, = [row for row in rows if row.get("event") == "parent_winner"]
                assert (winner["requested_backend"] == "parity") == (parity_first != failure), rows
                exporters = [row for row in rows if row.get("event") == "stage_entry"
                             and row.get("stage") in {"strategy", "encode-controller", "parity_export"}]
                if parity_first and not failure:
                    assert exporters and all(row["worker_pid"] == selected["pid"] for row in exporters)
            if not parent_death:
                for worker in workers:
                    assert not Path(f"/proc/{worker}").exists(), worker
                rows = records(phases, final=True)
                assert len([row for row in rows if row.get("event") == "parent_terminal"]) == len(workers)
        finally:
            if process.poll() is None:
                process.kill()
                process.wait(timeout=20)
            for write in writes:
                if write >= 0:
                    os.close(write)
            for worker in workers:
                try:
                    os.kill(worker, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    os.waitpid(worker, os.WNOHANG)
                except ChildProcessError:
                    pass


def memory_limit(binary, scratch, updated_limit=None):
    with tempfile.TemporaryDirectory(dir=scratch) as temporary:
        root = Path(temporary)
        gate_read, gate_write = os.pipe()
        env = dict(os.environ, ACACIA_PHASE_RECORDS=str(root),
                   ACACIA_TEST_SYNTHESIS_PARITY_VERDICT_FD=str(gate_read),
                   ACACIA_TEST_SYNTHESIS_PARITY_RSS_BYTES=str(144 * 1024 * 1024))
        flags = ["--parity-memory-share=equal"]
        if updated_limit is not None:
            (root / "memory.max").write_text(str(800 * 1024 * 1024))
            (root / "memory.current").write_text(str(350 * 1024 * 1024))
            env["ACACIA_TEST_CGROUP_DIRECTORY"] = str(root)
            flags = ["--parity-memory-share=headroom"]

        def limit():
            resource.setrlimit(resource.RLIMIT_AS, (256 * 1024 * 1024, 256 * 1024 * 1024))

        process = subprocess.Popen([binary, "-f", "G o", "-i", "", "-o", "o", "--arms", "both:parity:spot",
                                    "-s", str(root / "controller.aag"), *flags], env=env, preexec_fn=limit,
                                   pass_fds=(gate_read,), stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        os.close(gate_read)
        try:
            if updated_limit is not None:
                Events(process).wait("synthesis_ready")
                # The over-share worker must survive while the scope has headroom.
                try:
                    process.wait(timeout=0.1)
                except subprocess.TimeoutExpired:
                    pass
                else:
                    raise AssertionError(("worker killed before limit change", process.returncode))
                if updated_limit:
                    (root / "next.max").write_text(updated_limit)
                    (root / "next.max").replace(root / "memory.max")
                else:
                    (root / "memory.max").unlink()
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 2 and not stdout, (stdout, stderr)
            rows = records(root, final=True)
            terminal, = [row for row in rows if row.get("event") == "parent_terminal"]
            assert terminal["reason"] == "rss_share" and terminal["signal"] == signal.SIGKILL, rows
            assert not (root / "controller.aag").exists()
        finally:
            os.close(gate_write)
            if process.poll() is None:
                process.kill()
                process.wait(timeout=20)


def stalled_extractor(binary, checker, scratch, mode, *, deadline_seconds=None):
    """Pipe gates fix proof order, turns and exits without timing margins."""
    rotated_watermark = mode in {"watermark-rotation", "watermark-recovered"}
    with tempfile.TemporaryDirectory(dir=scratch) as temporary:
        root = Path(temporary)
        target = root / ("c" * 250 if mode == "long-name" else "controller.aag")
        spec = root / "spec.tlsf"
        spec.write_text('''INFO { TITLE: "selection race" SEMANTICS: Mealy TARGET: Mealy }
MAIN { INPUTS { i; } OUTPUTS { o; } GUARANTEE { G (o <-> i); } }
''')
        gates = [os.pipe() for _ in range(9)]
        env = dict(os.environ, ACACIA_PHASE_RECORDS=str(root),
                   ACACIA_TEST_SYNTHESIS_VERDICT_FD=str(gates[0][0]),
                   ACACIA_TEST_SYNTHESIS_PARITY_VERDICT_FD=str(gates[1][0]),
                   ACACIA_TEST_SYNTHESIS_EXPORT_FD=str(gates[2][0]),
                   ACACIA_TEST_SYNTHESIS_PARITY_EXPORT_FD=str(gates[3][0]),
                   ACACIA_TEST_SYNTHESIS_GRACE_FD=str(gates[4][0]),
                   ACACIA_TEST_SYNTHESIS_SELECTION_FD=str(gates[5][0]),
                   ACACIA_TEST_SYNTHESIS_OBLIGATION_VERDICT_FD=str(gates[6][0]),
                   ACACIA_TEST_SYNTHESIS_OBLIGATION_EXPORT_FD=str(gates[8][0]),
                   ACACIA_TEST_SYNTHESIS_FAIL_PID=str(root / "fail-pid"))
        env.pop("ACACIA_OUTER_DEADLINE_MONOTONIC", None)
        if deadline_seconds is not None:
            env["ACACIA_OUTER_DEADLINE_MONOTONIC"] = repr(time.monotonic() + deadline_seconds)
        # ASan increases resident memory too; retain the simulated pressure ratios.
        scope_mib = 1024**2 * (2 if os.environ.get("ACACIA_TEST_SKIP_RLIMIT_AS") == "1" else 1)
        # Every extraction case owns its scope budget, independent of the caller's cgroup.
        env["ACACIA_TEST_CGROUP_DIRECTORY"] = str(root)
        (root / "memory.max").write_text(str(5 * 1024**3))
        (root / "memory.current").write_text(str(320 * scope_mib))
        pressure = mode in {"headroom", "scan", "growth", "failure-pressure", "failure-blocked",
                            "original-running", "turns-legacy", "turns-parity", "round-robin",
                            "latent", "failure-reclaim", "discard-pending", "descendant-pending",
                            "cow-growth", "watermark", "original-growing"} or rotated_watermark
        if pressure:
            maximum = 1024 if mode == "cow-growth" else 512
            (root / "memory.max").write_text(str(maximum * scope_mib))
            # Stopped workers' charges are included; 128 MiB of usable headroom otherwise.
            used = 460 if mode in {"headroom", "failure-pressure", "failure-blocked",
                                   "failure-reclaim"} else 240 if mode == "original-growing" else 320
            (root / "memory.current").write_text(str(used * scope_mib))
        if mode == "scan":
            env["ACACIA_TEST_SYNTHESIS_PARITY_RSS_BYTES"] = str(160 * 1024 * 1024)
        if mode in {"growth", "cow-growth"}:
            env["ACACIA_TEST_SYNTHESIS_LEGACY_EXPORT_RSS_BYTES"] = str(144 * 1024 * 1024)
        if mode == "cow-growth":
            env["ACACIA_TEST_SYNTHESIS_LEGACY_COW_BYTES"] = str(80 * 1024 * 1024)
        if mode == "latent":
            env["ACACIA_TEST_SYNTHESIS_PARITY_LATENT_BYTES"] = str(192 * 1024 * 1024)
        if mode in {"discard-pending", "descendant-pending"}:
            env["ACACIA_TEST_SYNTHESIS_DISCARD_PID"] = str(root / "discard-pid")
            env["ACACIA_TEST_SYNTHESIS_DISCARD_FD"] = str(gates[7][0])
        if mode == "descendant-pending":
            env["ACACIA_TEST_SYNTHESIS_PARITY_DESCENDANT"] = "1"
        if mode == "original-ceiling":
            env["ACACIA_TEST_SYNTHESIS_LEGACY_EXPORT_RSS_BYTES"] = str(128 * 1024 * 1024)
        if mode in {"watermark", "original-growing"} or rotated_watermark:
            env["ACACIA_TEST_SYNTHESIS_LEGACY_EXPORT_RSS_BYTES"] = str(80 * scope_mib)
        if rotated_watermark:
            env["ACACIA_TEST_SYNTHESIS_PARITY_EXPORT_RSS_BYTES"] = str(8 * scope_mib)
            env["ACACIA_TEST_SYNTHESIS_OBLIGATION_EXPORT_RSS_BYTES"] = str(32 * scope_mib)
        if mode in {"no-limit", "unreadable-limit", "no-limit-share", "unreadable-share",
                    "master-no-limit", "master-unreadable"}:
            if mode.startswith("no-limit") or mode == "master-no-limit":
                (root / "memory.max").write_text("max")
            else:
                (root / "memory.max").unlink()
                (root / "memory.max").mkdir()  # A real read error, including when run as root.
        if mode == "stop-pending":
            env["ACACIA_TEST_SYNTHESIS_STOP_FD"] = str(gates[7][0])
        if mode in {"failure-pressure", "failure-reclaim", "watermark"} or rotated_watermark:
            env["ACACIA_TEST_SYNTHESIS_RECLAIM_FD"] = str(gates[7][0])
        unfinished = mode in {"unfinished", "unfinished-conflict", "round-robin", "latent",
                              "failure-reclaim", "discard-pending", "descendant-pending"}
        if mode in {"conflict", "unfinished-conflict", "discard-pending", "descendant-pending"}:
            env["ACACIA_TEST_SYNTHESIS_CONFLICT"] = "1"
        arms = "real:small:backward"
        if mode not in {"alone", "master-no-limit", "master-unreadable"}:
            arms += ",both:parity:spot"
        three = mode in {"scan", "failure-pressure", "failure-blocked", "undecided", "round-robin",
                         "turns-legacy", "turns-parity", "stop-pending", "watermark"} or rotated_watermark
        if mode == "failure-reclaim":
            arms += ",unreal:formula:backward"
            env["ACACIA_TEST_CHILD_MODES"] = f"normal,normal,wait:{gates[6][0]}"
        elif three:
            arms += ",both:obligation:spot"
        def inherit_soft_limit():
            resource.setrlimit(resource.RLIMIT_AS, (256 * 1024**2, resource.RLIM_INFINITY))

        process = subprocess.Popen([binary, "-T", str(spec), "--arms", arms, "--spot-fast", "off",
                                    "-s", str(target)],
                                   env=env, pass_fds=tuple(read for read, _ in gates),
                                   preexec_fn=inherit_soft_limit if mode == "sole-fallback-soft" else None,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for read, _ in gates:
            os.close(read)
        writes = [write for _, write in gates]

        def release(index):
            os.close(writes[index])
            writes[index] = -1

        def wait_record(reason, **fields):
            expected = {"reason": reason, **fields}
            end = time.monotonic() + 20
            while not any(expected.items() <= row.items() for row in records(root)):
                assert process.poll() is None and time.monotonic() < end, (expected, records(root))
                select.select([], [], [], .001)

        try:
            events = Events(process)
            ready = events.wait("synthesis_ready", 3 if three else 1 if mode in {"alone", "master-no-limit", "master-unreadable"} else 2)
            pids = {row["worker_kind"]: row["pid"] for row in ready}
            if mode == "failure-reclaim":
                opposite, = [row["pid"] for row in events.wait("child_group", 3)
                             if row["pid"] not in pids.values()]
                pids["opposite"] = opposite
            first_kind = "parity" if mode in {"growth", "cow-growth", "undecided",
                                              "no-limit", "unreadable-limit"} else "legacy"
            release(1 if first_kind == "parity" else 0)
            events.wait("synthesis_proved")
            events.wait("synthesis_selecting")
            # Keep unfinished proofs gated until they receive their own turn.
            if mode not in {"alone", "master-no-limit", "master-unreadable"} and not unfinished and not rotated_watermark:
                release(0 if first_kind == "parity" else 1)
                events.wait("synthesis_proved", 2)
            if mode in {"scan", "failure-blocked", "turns-legacy", "turns-parity", "stop-pending",
                        "watermark"} or rotated_watermark:
                release(6)
                events.wait("synthesis_proved", 2 if rotated_watermark else 3)
            release(5)
            selected, = events.wait("synthesis_selected")
            assert selected["pid"] == pids[first_kind], (selected, ready)
            events.wait("synthesis_turn")
            original_limit = resource.prlimit(selected["pid"], resource.RLIMIT_AS)
            if mode in {"sole-fallback", "sole-fallback-soft"}:
                fallback_limit = resource.prlimit(pids["parity"], resource.RLIMIT_AS)
            if mode == "sole-fallback-soft":
                assert original_limit == (256 * 1024**2, resource.RLIM_INFINITY), original_limit
                assert fallback_limit == original_limit, fallback_limit
            assert not target.exists()
            if mode == "fallback":
                private, = root.glob(".acacia-private-*")
                (private / "0").write_text("partial controller\n")
            if mode.startswith("failure-"):
                (root / "fail-pid").write_text(str(selected["pid"]))
                release(2)
                if mode in {"failure-pressure", "failure-reclaim"}:
                    events.wait("synthesis_reclaimed")
                    reclaimed = pids["opposite" if mode == "failure-reclaim" else "obligation"]
                    assert not Path(f"/proc/{reclaimed}").exists()
                    wait_record("extraction_irrelevant")
                    assert any(row.get("reason") == "extraction_irrelevant"
                               and row["worker_pid"] == reclaimed for row in records(root))
                    wait_stopped(pids["parity"])
                    (root / "memory.current").write_text(str(320 * scope_mib))
                    release(7)
                    if mode == "failure-reclaim":
                        turns = events.wait("synthesis_turn", 2)
                        assert turns[-1]["worker_pid"] == pids["parity"], turns
                        release(1)
                        events.wait("synthesis_proved", 2)
                    events.wait("synthesis_selected", 2)
                    release(3)
                    expected = "parity"
            elif mode == "boundary":
                os.write(writes[4], b"e")
                events.wait("synthesis_exit_boundary")
                release(2)
            elif mode == "latent":
                wait_stopped(pids["parity"])
                status = dict(line.split(":", 1) for line in
                              Path(f"/proc/{pids['parity']}/status").read_text().splitlines())
                data = int(status["VmData"].split()[0]) * 1024
                anon = int(status["RssAnon"].split()[0]) * 1024
                rss = int(status["VmRSS"].split()[0]) * 1024
                assert data - anon > 128 * 1024 * 1024 > rss + max(64 * 1024 * 1024, rss)
                release(1)  # Fault the old mapping immediately if the worker is resumed.
                os.write(writes[4], b"x")
                wait_record("scope_headroom")
                wait_record("no_alternative")
                wait_stopped(pids["parity"])
                assert not any(row.get("reason") == "fallback" for row in records(root))
                release(2)
                expected = "legacy"
            elif mode in {"master-no-limit", "master-unreadable"}:
                os.write(writes[4], b"x")
                release(2)
                expected = "legacy"
            elif mode in {"no-limit", "unreadable-limit"}:
                os.write(writes[4], b"x")
                wait_record("scope_headroom")
                wait_record("no_alternative")
                wait_stopped(pids["legacy"])
                assert not any(row.get("reason") == "fallback" for row in records(root))
                release(3)
                expected = "parity"
            elif mode == "original-growing":
                os.write(writes[2], b"x")
                events.wait("synthesis_grown")
                (root / "memory.current").write_text(str(320 * scope_mib))
                os.write(writes[4], b"x")
                wait_record("scope_headroom")
                wait_record("no_alternative")
                wait_stopped(pids["parity"])
                assert not any(row.get("reason") == "fallback" for row in records(root))
                # Same headroom admits the same candidate once the original stops climbing.
                os.write(writes[4], b"x")
                events.wait("synthesis_selected", 2)
                assert_running(pids["legacy"])
                release(2)
                expected = "legacy"
            elif mode == "round-robin":
                for count, kind in enumerate(("parity", "obligation", "parity", "obligation"), 2):
                    os.write(writes[4], b"x")
                    turns = events.wait("synthesis_turn", count)
                    assert turns[-1]["worker_pid"] == pids[kind], turns
                    assert_running(pids["legacy"])
                    wait_stopped(pids["obligation" if kind == "parity" else "parity"])
                assert [row["worker_pid"] for row in turns] == [
                    pids[kind] for kind in ("legacy", "parity", "obligation", "parity", "obligation")]
                release(6)
                events.wait("synthesis_selected", 2)
                release(8)
                expected = "obligation"
            elif unfinished:
                os.write(writes[4], b"x")
                turns = events.wait("synthesis_turn", 2)
                assert turns[-1]["worker_pid"] == pids["parity"], turns
                assert_running(pids["legacy"])
                soft, hard = resource.prlimit(pids["parity"], resource.RLIMIT_AS)
                if os.environ.get("ACACIA_TEST_SKIP_RLIMIT_AS") != "1":
                    assert soft != resource.RLIM_INFINITY and hard == original_limit[1], (soft, hard)
                assert not any(row.get("event") == "parent_verdict"
                               and row["worker_pid"] == pids["parity"] for row in records(root))
                if mode in {"discard-pending", "descendant-pending"}:
                    discarded = (events.wait("synthesis_descendant")[0]["pid"]
                                 if mode == "descendant-pending" else pids["parity"])
                    (root / "discard-pid").write_text(str(discarded))
                release(1)
                events.wait("synthesis_proved", 2)
                if mode in {"discard-pending", "descendant-pending"}:
                    events.wait("synthesis_discard_pending")
                    assert_running(pids["legacy"])
                    assert len([row for row in events.rows
                                if row.get("stage") == "synthesis_turn"]) == 2
                    process.send_signal(signal.SIGTERM)
                    wait_record("interrupted")
                    release(7)
                    stdout, stderr = process.communicate(timeout=20)
                    assert process.returncode == 2 and not stdout, (stdout, stderr)
                    assert not target.exists() and not list(root.glob(".acacia-*"))
                    assert all(not Path(f"/proc/{pid}").exists() for pid in pids.values())
                    assert not Path(f"/proc/{discarded}").exists()
                    return
                expected = "legacy" if mode == "unfinished-conflict" else "parity"
                if mode == "unfinished-conflict":
                    wait_record("verdict_conflict")
                else:
                    events.wait("synthesis_selected", 2)
                    turns = events.wait("synthesis_turn", 3)
                    assert turns[-1]["worker_pid"] == pids[expected], turns
                release(2 if expected == "legacy" else 3)
            else:
                os.write(writes[4], b"x")
                if mode == "stop-pending":
                    events.wait("synthesis_selected", 2)
                    assert_running(pids["legacy"])
                    os.write(writes[4], b"x")
                    events.wait("synthesis_stop_pending")
                    assert_running(pids["legacy"])
                    os.write(writes[4], b"t")
                elif mode in {"alone", "headroom", "conflict"}:
                    reason = {"headroom": "scope_headroom", "conflict": "verdict_conflict",
                              "alone": "no_alternative"}[mode]
                    wait_record(reason)
                    if mode != "alone":
                        wait_stopped(pids["parity"])
                        assert not any(row.get("event") == "parent_verdict"
                                       and row["worker_pid"] == pids["parity"] for row in records(root))
                    if mode == "alone":
                        os.write(writes[4], b"t")
                    else:
                        assert_running(pids["legacy"])
                        release(2)
                        expected = "legacy"
                else:
                    turns = events.wait("synthesis_turn", 2)
                    expected = "obligation" if mode == "scan" or rotated_watermark else (
                        "legacy" if first_kind == "parity" else "parity")
                    assert turns[-1]["worker_pid"] == pids[expected], (turns, pids)
                    events.wait("synthesis_selected", 2)
                    assert_running(selected["pid"])
                    if mode == "scan":
                        wait_record("scope_headroom")
                        wait_stopped(pids["parity"])
                    if mode == "undecided":
                        wait_stopped(pids["obligation"])
                    if mode in {"growth", "cow-growth"}:
                        soft, hard = resource.prlimit(pids["legacy"], resource.RLIMIT_AS)
                        assert soft != resource.RLIM_INFINITY and hard == original_limit[1], (soft, hard)
                        if mode == "cow-growth":
                            status = dict(line.split(":", 1) for line in
                                          Path(f"/proc/{pids['legacy']}/status").read_text().splitlines())
                            mapped = int(status["VmSize"].split()[0]) * 1024
                            rss = int(status["VmRSS"].split()[0]) * 1024
                            shared = int(status["RssAnon"].split()[0]) * 1024
                            assert shared >= 80 * 1024 * 1024, status
                            rollup = dict(line.split(":", 1) for line in
                                          Path(f"/proc/{pids['legacy']}/smaps_rollup").read_text().splitlines()
                                          if ":" in line)
                            assert int(rollup["Shared_Dirty"].split()[0]) >= 80 * 1024, rollup
                            assert 0 < soft - mapped <= max(64 * 1024 * 1024, rss), (soft, status)
                        os.write(writes[2], b"x")  # Grow after SIGCONT, then block export again.
                        failed, = events.wait("synthesis_allocation_failed")
                        assert failed["pid"] == pids["legacy"], failed
                        wait_record("exit")
                        assert not Path(f"/proc/{pids['legacy']}").exists()
                        release(3)
                    elif mode in {"original-running", "original-ceiling"}:
                        if mode == "original-ceiling":
                            (root / "fail-pid").write_text(str(pids["parity"]))
                            release(3)
                            wait_record("exit")
                            assert not Path(f"/proc/{pids['parity']}").exists()
                        else:
                            (root / "memory.current").write_text(str(320 * scope_mib))
                            os.write(writes[4], b"x")
                            wait_record("no_alternative")
                            assert_running(pids["parity"])
                        assert_running(pids["legacy"])
                        assert resource.prlimit(pids["legacy"], resource.RLIMIT_AS) == original_limit
                        release(2)
                        expected = "legacy"
                    elif rotated_watermark:
                        os.write(writes[8], b"x")
                        grown, = events.wait("synthesis_grown")
                        assert grown["pid"] == pids["obligation"], grown
                        release(1)
                        os.write(writes[4], b"x")
                        turns = events.wait("synthesis_turn", 3)
                        assert turns[-1]["worker_pid"] == pids["parity"], turns
                        events.wait("synthesis_proved", 3)
                        events.wait("synthesis_selected", 3)
                        events.wait("synthesis_turn", 4)  # B publishes its proof after resumption.
                        wait_stopped(pids["obligation"])
                        os.write(writes[3], b"x")
                        grown = events.wait("synthesis_grown", 2)
                        assert grown[-1]["pid"] == pids["parity"], grown
                        os.write(writes[2], b"x")
                        grown = events.wait("synthesis_grown", 3)
                        assert grown[-1]["pid"] == pids["legacy"], grown
                        (root / "memory.current").write_text(str(432 * scope_mib))
                        events.wait("synthesis_reclaimed")
                        assert not Path(f"/proc/{pids['parity']}").exists()
                        wait_stopped(pids["obligation"])
                        assert_running(pids["legacy"])
                        # B's reap either restores headroom or still requires stopped A's charge.
                        used = 240 if mode == "watermark-recovered" else 424
                        (root / "memory.current").write_text(str(used * scope_mib))
                        os.write(writes[7], b"x")
                        if mode == "watermark-rotation":
                            events.wait("synthesis_reclaimed", 2)
                            assert not Path(f"/proc/{pids['obligation']}").exists()
                            (root / "memory.current").write_text(str(392 * scope_mib))
                            release(7)
                            os.write(writes[4], b"x")
                            wait_record("no_alternative")
                        else:
                            # Recovered headroom must retain A and permit another turn.
                            os.write(writes[4], b"x")
                            turns = events.wait("synthesis_turn", 5)
                            assert turns[-1]["worker_pid"] == pids["obligation"], turns
                            assert_running(pids["obligation"])
                            wait_record("scope_reserve", event="parent_terminal", worker_pid=pids["parity"])
                        victims = [row["worker_pid"] for row in records(root)
                                   if row.get("event") == "parent_terminal"
                                   and row.get("reason") == "scope_reserve"]
                        assert victims == [pids[kind] for kind in (
                            ("parity", "obligation") if mode == "watermark-rotation" else ("parity",))], victims
                        assert_running(pids["legacy"])
                        assert resource.prlimit(pids["legacy"], resource.RLIMIT_AS) == original_limit
                        release(2)
                        expected = "legacy"
                    elif mode == "watermark":
                        os.write(writes[2], b"x")
                        events.wait("synthesis_grown")
                        used = 400 * scope_mib
                        (root / "memory.current").write_text(str(used))
                        events.wait("synthesis_reclaimed")
                        wait_record("scope_reserve")
                        assert not Path(f"/proc/{pids['parity']}").exists()
                        # Reclaim while more than the final eighth still remains.
                        assert 512 * scope_mib - used > 512 * scope_mib // 8
                        assert_running(pids["legacy"])
                        assert resource.prlimit(pids["legacy"], resource.RLIMIT_AS) == original_limit
                        release(7)
                        os.write(writes[4], b"x")
                        wait_record("no_alternative")
                        wait_stopped(pids["obligation"])
                        assert not any(row.get("reason") == "fallback" and
                                       row["worker_pid"] == pids["obligation"] for row in records(root))
                        (root / "memory.current").write_text(str(280 * scope_mib))
                        os.write(writes[4], b"x")
                        turns = events.wait("synthesis_turn", 3)
                        assert turns[-1]["worker_pid"] == pids["obligation"], turns
                        events.wait("synthesis_selected", 3)
                        release(2)
                        expected = "legacy"
                    elif mode in {"sole-fallback", "sole-fallback-soft"}:
                        soft, hard = resource.prlimit(pids["parity"], resource.RLIMIT_AS)
                        assert soft != hard, (soft, hard)
                        if mode == "sole-fallback-soft":
                            assert soft < 256 * 1024**2 and hard == resource.RLIM_INFINITY
                        os.kill(pids["legacy"], signal.SIGKILL)
                        wait_record("sole_extractor")
                        restored = resource.prlimit(pids["parity"], resource.RLIMIT_AS)
                        assert restored == fallback_limit, (fallback_limit, restored)
                        release(3)
                    elif mode.startswith("turns-"):
                        total = 7 if mode == "turns-legacy" else 6
                        for count in range(3, total + 1):
                            os.write(writes[4], b"x")
                            turns = events.wait("synthesis_turn", count)
                            assert_running(pids["legacy"])
                            wait_stopped(pids["parity" if count % 2 else "obligation"])
                        assert [row["worker_pid"] for row in turns] == [
                            pids[kind] for kind in ("legacy", "parity", "obligation", "parity",
                                                   "obligation", "parity", "obligation")][:total]
                        previous = {}
                        for row in turns:
                            remaining = row["deadline_ns"] - row["started_ns"]
                            initial = remaining // 4 if deadline_seconds else 2_000_000_000
                            quantum = (previous[row["worker_pid"]] * 2
                                       if row["worker_pid"] in previous else initial)
                            if deadline_seconds:
                                quantum = min(quantum, remaining)
                            assert row["quantum_ns"] == quantum, turns
                            previous[row["worker_pid"]] = quantum
                        expected = mode.removeprefix("turns-")
                        # Either running extractor can publish first.
                        release(2 if expected == "legacy" else 3)
                    else:
                        release({"parity": 3, "legacy": 2, "obligation": 8}[expected])
            stdout, stderr = process.communicate(timeout=20)
            rows = records(root, final=True)
            if mode == "unfinished-conflict":
                assert not any(row.get("event") == "parent_verdict"
                               and row["worker_pid"] == pids["parity"] for row in rows), rows
                assert not any(row.get("event") == "stage_entry"
                               and row.get("stage") == "parity_export"
                               and row["worker_pid"] == pids["parity"] for row in rows), rows
            if mode in {"alone", "failure-blocked", "stop-pending"}:
                expected_code = 3 if mode == "failure-blocked" else 2
                assert process.returncode == expected_code and not stdout, (process.returncode, stdout, stderr)
                assert not target.exists()
                if mode in {"alone", "stop-pending"}:
                    assert b'"stage":"deadline","status":"expired"' in stderr, stderr
                if mode == "failure-blocked":
                    assert any(row.get("reason") == "extraction_failed" for row in rows), rows
            else:
                assert process.returncode == 0 and stdout.endswith(b"REALIZABLE\n"), (stdout, stderr)
                checked = subprocess.run([checker, str(spec), str(target)],
                                         capture_output=True, timeout=20)
                assert checked.returncode == 0 and checked.stdout == b"verified\n", checked
                published, = [row for row in rows if row.get("event") == "parent_extraction"
                              and row["reason"] == "published"]
                winner_kind = ("legacy" if mode == "boundary" else "parity" if mode in {
                    "growth", "cow-growth", "failure-pressure"} else expected)
                assert published["worker_pid"] == pids[winner_kind], rows
                if mode in {"growth", "cow-growth"}:
                    terminal, = [row for row in rows if row.get("event") == "parent_terminal"
                                 and row["worker_pid"] == pids["legacy"]]
                    assert terminal["exit_code"] == 3 and terminal["signal"] == 0, terminal
                if mode in {"original-running", "original-ceiling"}:
                    assert not any(row.get("reason") in {"scope_headroom", "rss_budget"}
                                   and row["worker_pid"] == pids["legacy"] for row in rows), rows
                if mode in {"master-no-limit", "master-unreadable"}:
                    budget, = [row for row in rows if row.get("event") == "parent_extraction"
                               and row["reason"] == "no_budget"]
                    assert budget["worker_pid"] == pids["legacy"], rows
                    assert not any(row.get("event") == "parent_extraction" and
                                   row["reason"] not in {"no_budget", "published"} for row in rows), rows
                elif mode in {"latent", "headroom", "conflict", "no-limit", "unreadable-limit"}:
                    assert not any(row.get("reason") == "fallback" for row in rows), rows
                else:
                    assert any(row.get("reason") == "fallback" for row in rows), rows
            assert not list(root.glob(".acacia-*")), list(root.iterdir())
            assert all(not Path(f"/proc/{row['pid']}").exists() for row in ready)
        finally:
            for fd in writes:
                if fd >= 0:
                    os.close(fd)
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=20)


def platform_selection(binary, scratch, unfinished=False):
    """Three ready proofs retain master's first-proof order and failure recovery."""
    with tempfile.TemporaryDirectory(dir=scratch) as temporary:
        root = Path(temporary)
        gates = [os.pipe() for _ in range(6)]
        settings = ("VERDICT", "PARITY_VERDICT", "OBLIGATION_VERDICT", "SELECTION",
                    "EXPORT", "PARITY_EXPORT")
        env = dict(os.environ, ACACIA_PHASE_RECORDS=str(root),
                   ACACIA_TEST_SYNTHESIS_FAIL_PID=str(root / "fail-pid"),
                   ACACIA_TEST_SYNTHESIS_GRACE_FD=str(gates[4][0]),
                   **{f"ACACIA_TEST_SYNTHESIS_{name}_FD": str(gates[i][0])
                      for i, name in enumerate(settings)})
        target = root / "controller.aag"
        process = subprocess.Popen([binary, "-f", "G (o <-> i)", "-i", "i", "-o", "o",
                                    "--arms", "real:small:backward,both:parity:spot,both:obligation:spot",
                                    "--spot-fast", "off", "-s", str(target)], env=env,
                                   pass_fds=tuple(read for read, _ in gates),
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        for read, _ in gates:
            os.close(read)
        writes = [write for _, write in gates]
        try:
            events = Events(process)
            ready = events.wait("synthesis_ready", 3)
            pids = {row["worker_kind"]: row["pid"] for row in ready}
            for index in range(1 if unfinished else 3):
                os.close(writes[index])
                writes[index] = -1
                events.wait("synthesis_proved", index + 1)
            events.wait("synthesis_selecting")
            os.close(writes[3])
            writes[3] = -1
            selected, = events.wait("synthesis_selected")
            assert selected["pid"] == pids["legacy"], selected
            (root / "fail-pid").write_text(str(pids["legacy"]))
            os.close(writes[4])
            writes[4] = -1
            if unfinished:
                os.close(writes[1])
                writes[1] = -1
            selected = events.wait("synthesis_selected", 2)
            assert selected[-1]["pid"] == pids["parity"], selected
            os.close(writes[5])
            writes[5] = -1
            stdout, stderr = process.communicate(timeout=20)
            assert process.returncode == 0 and stdout.endswith(b"REALIZABLE\n"), (stdout, stderr)
            oracle = check(Aiger.read(target), 0, lambda state, letter:
                           state if letter["o"] == letter["i"] else None, moore=False)
            assert oracle.valid, oracle
            if not RSS_SAMPLING_AVAILABLE:
                assert not any(row.get("event") == "parent_extraction" and
                               row["reason"] != "published" for row in records(root, final=True))
        finally:
            for fd in writes:
                if fd >= 0:
                    os.close(fd)
            if process.poll() is None:
                process.terminate()
                process.communicate(timeout=20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("binary", type=Path)
    parser.add_argument("scratch", type=Path)
    parser.add_argument("checker", type=Path)
    args = parser.parse_args()
    binary = str(args.binary.resolve())
    platform_selection(binary, args.scratch)
    platform_selection(binary, args.scratch, unfinished=True)
    if not RSS_SAMPLING_AVAILABLE:
        print("Master selection/failure recovery passed; extraction turns require Linux RSS sampling")
        return
    libc = ctypes.CDLL(None, use_errno=True)
    assert libc.prctl(36, 1, 0, 0, 0) == 0  # Adopt children when their parent is killed.
    for mode in ("fallback", "alone", "headroom", "conflict", "scan", "growth",
                 "failure-pressure", "failure-blocked", "boundary", "turns-legacy",
                 "turns-parity", "undecided", "original-running", "original-ceiling",
                 "sole-fallback", "sole-fallback-soft", "stop-pending", "unfinished", "unfinished-conflict",
                 "round-robin", "latent", "discard-pending", "failure-reclaim", "long-name",
                 "cow-growth", "descendant-pending", "watermark", "watermark-rotation",
                 "watermark-recovered", "original-growing",
                 "no-limit", "unreadable-limit", "no-limit-share", "unreadable-share",
                 "master-no-limit", "master-unreadable"):
        if mode in {"growth", "cow-growth", "sole-fallback", "sole-fallback-soft", "latent"} and os.environ.get("ACACIA_TEST_SKIP_RLIMIT_AS") == "1":
            print(f"Skipping {mode} RLIMIT_AS case: incompatible with ASan shadow memory")
            continue
        print(f"Checking extractor case: {mode}", flush=True)
        stalled_extractor(binary, str(args.checker.resolve()), args.scratch, mode)
    stalled_extractor(binary, str(args.checker.resolve()), args.scratch, "turns-legacy",
                      deadline_seconds=60)
    for parity_first in (False, True):
        run(binary, args.scratch, parity_first=parity_first)
        run(binary, args.scratch, parity_first=parity_first, failure=True)
    run(binary, args.scratch, interrupt=True)
    run(binary, args.scratch, parent_death=True)
    run(binary, args.scratch, unreal=True)
    if os.environ.get("ACACIA_TEST_SKIP_RLIMIT_AS") == "1":
        print("Skipping RLIMIT_AS case: incompatible with ASan shadow memory")
    else:
        memory_limit(binary, args.scratch)
        for updated_limit in (str(400 * 1024 * 1024), "max", ""):
            memory_limit(binary, args.scratch, updated_limit)
    print("Parity selection, fallback, cancellation, parent death and RSS supervision passed")


if __name__ == "__main__":
    main()
