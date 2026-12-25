"""Regression checks for the campaign TLSF entry points."""

import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest


CAV = Path(__file__).resolve().parents[2] / "benchmarking/cav"
TOOLS = {"ltlsynt": "LTLSYNT", "acacia1x": "ACACIA1X"}
sys.path.insert(0, str(CAV.parent))
from benchlib import RunResult, SOLVED, classify_run  # noqa: E402


def executable(path, body):
    path.write_text(f"#!{sys.executable}\n{body}")
    path.chmod(0o755)
    return str(path)


def converter(tmp_path, partition=".inputs i\n.outputs o\n", extra="", *, formula='G ("i")'):
    return executable(tmp_path / "syfco", f"""
from pathlib import Path
import sys
if '--print-semantics' in sys.argv:
    print('Mealy')
    sys.exit(0)
Path(sys.argv[sys.argv.index('--part-file') + 1]).write_text({partition!r})
{extra}
print({formula!r})
""")


def invocation(tool, solver, source, **env):
    return [CAV / f"{tool}-T", "-T", source], {**os.environ, TOOLS[tool]: solver, **env}


def invoke(tool, solver, source, **env):
    command, child_env = invocation(tool, solver, source, **env)
    return subprocess.run(command, env=child_env, capture_output=True, timeout=5)


@pytest.mark.parametrize("tool", TOOLS)
@pytest.mark.parametrize("stdout,stderr,code,decisive", [
    (b"REALIZABLE\r\n", b"diagnostic\xff\r\n", 0, True),
    (b"UNREALIZABLE", b"", 1, True),
    (b"", b"parse error\n", 2, False),
    (b"", b"UNKNOWN\n", 3, False),
    (b"UNREALIZABLE\n", b"", 124, False),
    (b"REALIZABLE\n", b"", -signal.SIGKILL, False),
    (b"REALIZABLE\nUNKNOWN\n", b"  UNKNOWN\n", 0, False),
    (b"REALIZABLE\n", b"  UNKNOWN\n", 0, False),
    (b"REALIZABLE\n", b"  TIMEOUT\n", 0, False),
    (b"", b"UNREALIZABLE\n", 1, False),
    (b"REALIZABLE\n", b"solver:/dev/fd/3:1: parse error:\n>>> G (req')\n", 0, False),
    (b"REALIZABLE\n", b"UNREALIZABLE\n", 0, False),
])
def test_front_preserves_solver_exit_and_streams(tmp_path, tool, stdout, stderr, code, decisive):
    source = tmp_path / "fixture.tlsf"
    source.touch()
    solver = executable(tmp_path / "solver", f"""
import os
import sys
os.write(1, {stdout!r})
os.write(2, {stderr!r})
if {code} < 0:
    os.kill(os.getpid(), {abs(code)})
sys.exit({code})
""")
    run = invoke(tool, solver, source, SYFCO=converter(tmp_path))
    assert (run.returncode, run.stdout, run.stderr) == (code, stdout, stderr)
    observation = RunResult(stdout.decode(errors="replace"), stderr.decode(errors="replace"), code, 0, False)
    assert (classify_run(observation, tool, cav_front=True) in SOLVED) == decisive


def test_ltlsynt_equals_filename_and_missing_override(tmp_path, monkeypatch):
    source = tmp_path / "-input [';]--n=11.tlsf"
    source.write_bytes(b"TLSF contents\n")
    solver = executable(tmp_path / "solver", """
import os
from pathlib import Path
import sys
assert len(sys.argv) == 4
assert sys.argv[1] == '--tlsf' and sys.argv[3] == '--realizability'
assert sys.argv[2].startswith('/dev/fd/')
assert Path(sys.argv[2]).read_bytes() == b'TLSF contents\\n'
assert 'SPOT_TLSF_PARSER' not in os.environ
print('REALIZABLE')
""")
    monkeypatch.chdir(tmp_path)
    run = invoke("ltlsynt", solver, source.name, SPOT_TLSF_PARSER="/invalid", SYFCO="/invalid")
    assert (run.returncode, run.stdout, run.stderr) == (0, b"REALIZABLE\n", b"")
    run = invoke("ltlsynt", solver, "fixture.tlsf/N=2")
    assert run.returncode == 2 and not run.stdout
    assert b"TLSF input file not found" in run.stderr


def test_ltlsynt_setup_errors(tmp_path, monkeypatch):
    source = tmp_path / "fixture.tlsf"
    source.touch()
    monkeypatch.delenv("LTLSYNT", raising=False)
    for args in ([], ["--invalid", source], ["-T", source]):
        run = subprocess.run([CAV / "ltlsynt-T", *args], capture_output=True, timeout=5)
        assert run.returncode == 2 and not run.stdout
    run = invoke("ltlsynt", tmp_path / "missing-binary", source)
    assert run.returncode == 2 and not run.stdout


def test_ltlsynt_unreadable_input(tmp_path):
    source = tmp_path / "fixture.tlsf"
    source.touch(mode=0o000)
    if os.access(source, os.R_OK):
        pytest.skip("test process can read mode-000 files")
    run = invoke("ltlsynt", "/bin/true", source)
    assert run.returncode == 2 and not run.stdout


@pytest.mark.parametrize("code,model,target,verdict", [
    (0, "Moore", "Mealy", b"REALIZABLE\r\n"),
    (1, "Mealy", "Moore", b"UNREALIZABLE\r\n"),
])
def test_ltlsynt_mixed_timing_warning(tmp_path, code, model, target, verdict):
    source = tmp_path / "fixture.tlsf"
    source.touch()
    first = f"/dev/fd/3:1.55-64: SEMANTICS declares a {model} system model, but ".encode()
    rest = (f"TARGET declares {target}; the specification is ambiguous, "
            f"the {model} composition is used\r\n").encode()
    binary_diagnostic = b"other diagnostic \xff"
    solver = executable(tmp_path / "solver", f"""
import os
import sys
import time
os.write(2, {first!r})
time.sleep(0.01)
os.write(2, {rest!r})
os.write(1, {verdict!r})
os.write(2, {binary_diagnostic!r})
sys.exit({code})
""")
    run = invoke("ltlsynt", solver, source)
    assert (run.returncode, run.stdout, run.stderr) == (2, verdict, first + rest + binary_diagnostic)


@pytest.mark.parametrize("ltlsynt,semml,signum,expected", [
    ("fast", "slow", None, (0, b"REALIZABLE\n", b"race-winner: ltlsynt\n")),
    ("fail", "answer", None, (1, b"UNREALIZABLE\n", b"race-winner: semml\n")),
    ("empty", "answer", None, (1, b"UNREALIZABLE\n", b"race-winner: semml\n")),
    ("mismatch", "answer", None, (1, b"UNREALIZABLE\n", b"race-winner: semml\n")),
    ("conflict", "answer", None, (1, b"UNREALIZABLE\n", b"race-winner: semml\n")),
    ("killed", "answer", None, (1, b"UNREALIZABLE\n", b"race-winner: semml\n")),
    ("fail", "fail", None, (2, b"", b"")),
    ("slow", "slow", signal.SIGTERM, (2, b"", b"")),
    ("slow", "slow", signal.SIGINT, (2, b"", b"")),
])
def test_peer_race(tmp_path, ltlsynt, semml, signum, expected):
    source = tmp_path / "fixture.tlsf"
    source.touch()
    stubs = {
        "slow": """
child = os.fork()
if child:
    marker = Path(sys.argv[0] + ".pids")
    marker.with_suffix(".tmp").write_text(f"{os.getpid()} {child}")
    marker.with_suffix(".tmp").rename(marker)
while True:
    signal.pause()
""",
        "fast": """
while not Path("semml.pids").exists():
    time.sleep(0.01)
print("REALIZABLE")
""",
        "fail": "print('UNKNOWN')\nsys.exit(2)",
        "empty": "sys.exit(1)",
        "mismatch": "print('REALIZABLE')\nsys.exit(1)",
        "conflict": "print('REALIZABLE\\nUNREALIZABLE')\nsys.exit(1)",
        "killed": "os.kill(os.getpid(), signal.SIGKILL)",
        "answer": """
while not Path("front.pid").exists() or not (pid := Path("front.pid").read_text()):
    time.sleep(0.01)
while Path("/proc", pid).exists():
    time.sleep(0.01)
print("extra output\\nUNREALIZABLE")
sys.exit(1)
""",
    }
    env = dict(os.environ)
    for name, mode in [("LTLSYNT", ltlsynt), ("SEMML_T", semml)]:
        path = tmp_path / ("solver" if name == "LTLSYNT" else "semml")
        body = """
import os, signal, sys, time
from pathlib import Path
"""
        if name == "LTLSYNT":
            body += 'Path("front.pid").write_text(str(os.getppid()))\n'
        if mode != "empty":
            body += """
print("noise" * 20000, flush=True)
print("noise" * 20000, file=sys.stderr)
"""
        env[name] = executable(path, body + stubs[mode])

    command = [CAV / "peer-race-T", "-T", source]
    with subprocess.Popen(command, env=env, cwd=tmp_path, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as process:
        try:
            if signum:
                deadline = time.monotonic() + 5
                while len(list(tmp_path.glob("*.pids"))) < 2:
                    assert time.monotonic() < deadline
                    time.sleep(0.01)
                process.send_signal(signum)
            stdout, stderr = process.communicate(timeout=1 if signum else 5)
        finally:
            if process.poll() is None:
                process.terminate()
        assert (process.returncode, stdout, stderr) == expected

    markers = list(tmp_path.glob("*.pids"))
    assert len(markers) == [ltlsynt, semml].count("slow")
    for marker in markers:
        for pid in marker.read_text().split():
            path = Path("/proc", pid)
            deadline = time.monotonic() + 2
            while path.exists():
                assert time.monotonic() < deadline, f"process {pid} survived"
                time.sleep(0.01)


@pytest.mark.parametrize("ap", ["TRUE", "req'"])
def test_acacia_quotes_formula_atoms_without_changing_partition(tmp_path, ap):
    syfco = shutil.which("syfco")
    if syfco is None:
        pytest.skip("SyFCo is optional for the conversion integration test")
    source = tmp_path / "review.tlsf"
    source.write_text(
        'INFO { TITLE: "small" DESCRIPTION: "review" SEMANTICS: Mealy TARGET: Mealy }\n'
        f'MAIN {{ INPUTS {{ {ap}; }} OUTPUTS {{ o; }} GUARANTEES {{ G ({ap}); }} }}\n'
    )
    expected_formula = f'(G ("{ap.lower()}"))\n'
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    solver = executable(tmp_path / "solver", f"""
from pathlib import Path
import sys
assert sys.argv[1:4] == ['-c', 'BOTH', '-F']
assert sys.argv[4].startswith('/dev/fd/')
assert Path(sys.argv[4]).read_text() == {expected_formula!r}
assert sys.argv[5:] == ['--ins', {ap.lower()!r}, '--outs', 'o']
assert not list(Path({str(scratch)!r}).iterdir())
print('UNREALIZABLE')
sys.exit(1)
""")
    run = invoke("acacia1x", solver, source, SYFCO=syfco, TMPDIR=str(scratch))
    assert (run.returncode, run.stdout, run.stderr) == (1, b"UNREALIZABLE\n", b"")
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("partition,reason", [
    (".inputs i\n", b"partition requires one .inputs and one .outputs"),
    (".inputs i\n.outputsExtra o\n", b"invalid partition declaration"),
    (".inputs i\n.outputs\n.outputs o\n", b"invalid partition declaration"),
    (".inputs req i req\n.outputs o\n", b"duplicate signal names"),
    (".inputs req\n.outputs req\n", b"duplicate signal names"),
])
def test_acacia_rejects_invalid_partition_before_solver_launch(tmp_path, partition, reason):
    source = tmp_path / "review.tlsf"
    source.touch()
    solver = executable(tmp_path / "solver", "print('UNREALIZABLE')\nraise SystemExit(1)")
    syfco = converter(tmp_path, partition, formula='G ("o" <-> "i")')
    run = invoke("acacia1x", solver, source, SYFCO=syfco)
    assert run.returncode == 2 and not run.stdout
    assert b"TLSF conversion failed" in run.stderr and reason in run.stderr


def test_acacia_accepts_explicitly_empty_partition_lists(tmp_path):
    source = tmp_path / "review.tlsf"
    source.touch()
    solver = executable(tmp_path / "solver", """
import sys
assert sys.argv[5:] == ['--ins', '', '--outs', '']
print('REALIZABLE')
""")
    syfco = converter(tmp_path, ".inputs\n.outputs\n", formula="true")
    run = invoke("acacia1x", solver, source, SYFCO=syfco)
    assert (run.returncode, run.stdout, run.stderr) == (0, b"REALIZABLE\n", b"")


def test_acacia_conversion_failure_exits_before_solver(tmp_path):
    source = tmp_path / "malformed.tlsf"
    source.touch()
    solver = executable(tmp_path / "solver", "print('solver must not run')")
    syfco = converter(tmp_path, extra="sys.exit('invalid TLSF')")
    run = invoke("acacia1x", solver, source, SYFCO=syfco, TLSF_FRONTEND_INSPECT="/must-not-run")
    assert run.returncode == 2 and not run.stdout
    assert b"TLSF conversion failed" in run.stderr and b"invalid TLSF" in run.stderr


@pytest.mark.parametrize("tool,phase,signum", [
    ("acacia1x", "conversion", signal.SIGTERM),
    ("acacia1x", "solve", signal.SIGTERM),
    ("acacia1x", "solve", signal.SIGINT),
    ("ltlsynt", "solve", signal.SIGTERM),
    ("ltlsynt", "solve", signal.SIGINT),
    ("ltlsynt", "ignore", signal.SIGTERM),
])
def test_front_cancellation(tmp_path, tool, phase, signum):
    source = tmp_path / "review.tlsf"
    source.touch()
    marker = tmp_path / "pid"
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    pause = f"""
import os
from pathlib import Path
import signal
Path({str(marker)!r}).write_text(str(os.getpid()))
while True:
    signal.pause()
"""
    syfco = converter(tmp_path, extra=pause if phase == "conversion" else "")
    worker_marker = tmp_path / "worker"
    solver = executable(tmp_path / "solver", f"""
import os
from pathlib import Path
import signal
import sys
worker = os.fork()
if worker == 0:
    while True:
        signal.pause()

def stop(signum, frame):
    os.kill(worker, signal.SIGKILL)
    os.waitpid(worker, 0)
    os.write(2, b'shutdown\\r\\n')
    if {phase!r} == 'ignore':
        return
    if {tool!r} == 'ltlsynt':
        os.write(1, b'REALIZABLE\\r\\n')
        sys.exit(0)
    signal.signal(signum, signal.SIG_DFL)
    os.kill(os.getpid(), signum)

for sig in (signal.SIGTERM, signal.SIGINT):
    signal.signal(sig, stop)
Path({str(worker_marker)!r}).write_text(str(worker))
os.write(1, b'solving\\r\\n')
os.write(2, b'diagnostic \\xff\\r\\n')
""" + pause)
    command, env = invocation(tool, solver, source, SYFCO=syfco, TMPDIR=str(scratch))
    with subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
        try:
            deadline = time.monotonic() + 5
            pid = ""
            while not pid and process.poll() is None and time.monotonic() < deadline:
                if marker.exists():
                    pid = marker.read_text()
                time.sleep(0.01)
            assert pid.isdecimal()
            assert (int(pid) == process.pid) == (tool == "acacia1x" and phase == "solve")
            process.send_signal(signum)
            output = process.communicate(timeout=2)
            if phase != "conversion":
                assert process.returncode == (2 if tool == "ltlsynt" else -signum)
                verdict = b"REALIZABLE\r\n" if tool == "ltlsynt" and phase == "solve" else b""
                assert output == (b"solving\r\n" + verdict, b"diagnostic \xff\r\nshutdown\r\n")
                assert not Path("/proc", worker_marker.read_text()).exists()
            else:
                assert process.returncode == 128 + signum
                assert output == (b"", b"")
            assert not Path("/proc", pid).exists()
            assert not list(scratch.iterdir())
        finally:
            if process.poll() is None:
                process.terminate()
                try:
                    process.communicate(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
