"""Acacia v1 conversion shared by the TLSF front and archive checker."""

import os
from pathlib import Path
import sys

BENCHMARKING = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BENCHMARKING))

from benchlib import read_part  # noqa: E402
from tlsf_pairs import convert_pair  # noqa: E402

BUILD_TESTS = BENCHMARKING.parent / "build/tests"


def convert(source, part, timeout=None, *, rewrite_strict=True, run_command=None):
    """Return the effective-Mealy formula, input/output partition, and converter name.

    Archive mode (rewrite_strict=False) uses pre-Strict SyFCo flags and preserves
    archived spelling.
    """
    if not source.is_file():
        raise FileNotFoundError(f"TLSF input file not found: {source}")
    formula, converter, _ = convert_pair(
        os.environ.get("SYFCO", "syfco"), source.absolute(), part, timeout,
        target="Mealy",
        canonicalizer=os.environ.get("LTL_FORMULA_CANONICALIZE", BUILD_TESTS / "ltl-formula-canonicalize"),
        fallback_inspect=os.environ.get("TLSF_FRONTEND_INSPECT", BUILD_TESTS / "tlsf-frontend-inspect"),
        rewrite_strict=rewrite_strict,
        quote_aps=rewrite_strict,
        require_format_rejection=True,
        run_command=run_command,
    )
    if not formula.strip():
        raise ValueError("converter returned an empty formula")
    partition = read_part(part)
    signals = [name for names in partition for name in names.split(",") if name]
    if len(set(signals)) != len(signals):
        raise ValueError("duplicate signal names in converted partition")
    return formula, partition, converter


def error_message(error):
    detail = getattr(error, "stderr", None) or getattr(error, "stdout", None)
    if isinstance(detail, bytes):
        detail = detail.decode("utf-8", errors="replace")
    return (detail or "").strip() or str(error)
