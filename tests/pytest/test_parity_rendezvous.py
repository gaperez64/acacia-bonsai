import json
from pathlib import Path
import runpy

import pytest


def test_partial_phase_record(tmp_path, monkeypatch):
    tests = Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(tests))
    records = runpy.run_path(str(tests / "check-parity-rendezvous.py"))["records"]
    path = tmp_path / "worker.jsonl"
    first = [{"step": 1}, {"step": 2}]
    with path.open("wb", buffering=0) as writer:
        writer.write(b'{"step":1}\n{"step":2}\n{"step":')
        assert records(tmp_path) == first
        writer.write(b"3}")
        assert records(tmp_path) == first
        with pytest.raises(AssertionError, match="unterminated"):
            records(tmp_path, final=True)
        writer.write(b"\n")
    assert records(tmp_path, final=True) == [*first, {"step": 3}]

    path.write_bytes(b'{"step":\n')
    with pytest.raises(json.JSONDecodeError):
        records(tmp_path)
