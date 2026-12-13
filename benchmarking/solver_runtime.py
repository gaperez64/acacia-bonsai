"""Shared solver verdict, process group and cgroup helpers."""

from __future__ import annotations

import os
import pathlib
import re
import signal
import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    import subprocess


VERDICT_RE = re.compile(r"(?:^[ \t]*|\]\s)(UNREALIZABLE|REALIZABLE)\s*$", re.MULTILINE)
TOOL_EXIT_CODES = {
    "acacia": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 2},
    # Acacia v1 reports UNKNOWN as 3, not 2.
    "acacia1x": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 3},
    # Verified behaviorally identical to Acacia: ltlsynt previously expressed
    # UNKNOWN=2 as a trailing special case instead of including it in its table.
    "ltlsynt": {"REALIZABLE": 0, "UNREALIZABLE": 1, "UNKNOWN": 2},
}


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


def current_cgroup(root=pathlib.Path("/sys/fs/cgroup"), proc=pathlib.Path("/proc/self/cgroup")):
    for line in proc.read_text().splitlines():
        if line.startswith("0::/"):
            return root / line[4:]
    raise RuntimeError("cgroup v2 membership unavailable")


def read_memory_events(cgroup):
    events = {}
    for line in (cgroup / "memory.events").read_text().splitlines():
        key, value = line.split()
        count = int(value)
        if count < 0 or key in events:
            raise ValueError("negative or duplicate memory.events counter")
        events[key] = count
    if not {"oom", "oom_kill"} <= events.keys():
        raise ValueError("incomplete memory.events")
    return events


def verdict_from_output(text: str | None, *, on_conflict: str = "last") -> str | None:
    """Parse line-anchored verdicts so a diagnostic containing the word cannot flip one.

    Accept bare verdicts and utils::vout-prefixed lines. Conflicting verdicts
    return None by default, or raise ValueError when on_conflict is "raise".
    """
    if not text:
        return None
    matches = VERDICT_RE.findall(text)
    verdicts = set(matches)
    if len(verdicts) > 1:
        if on_conflict == "raise":
            raise ValueError(f"conflicting printed verdicts: {sorted(verdicts)}")
        return None
    return matches[-1] if matches else None
