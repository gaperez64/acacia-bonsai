#!/usr/bin/env python3
"""Check Acacia v1's pre-Strict inputs against all 1,524 archived pairs."""

import argparse
from collections import Counter
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

from tlsf_front import BENCHMARKING, convert, error_message  # noqa: E402
from benchlib import build_pair_command, read_part  # noqa: E402
from suite_paths import load_tlsf_source_map  # noqa: E402


def main():
    parser = argparse.ArgumentParser(
        description=__doc__,
        epilog="Runs only converters. Exit 0 requires all 1,524 pairs and Acacia v1 commands to match.",
    )
    parser.add_argument("corpus", type=Path, help="directory of TLSF sources")
    parser.add_argument("pairs", type=Path, help="baseline driver/pairs directory")
    args = parser.parse_args()
    if not args.pairs.is_dir():
        parser.error(f"baseline pairs directory missing: {args.pairs}")
    suite = BENCHMARKING.parent / "tests/suites/benchmarks/syntcomp26"
    sources = load_tlsf_source_map(suite / "tlsf-sources.tsv", tlsf_corpus=args.corpus)
    names = [name for line in (suite / "all.list").read_text().splitlines()
             if (name := line.strip()) and not name.startswith("#")]
    if len(names) != 1524 or len(set(names)) != 1524 or set(names) != sources.keys():
        parser.error("expected 1,524 distinct listed instances matching tlsf-sources.tsv")

    matched = missing = mismatched = failed = 0
    converters = Counter()
    for name in names:
        reference = args.pairs / name
        reference_part = reference.with_suffix(".part")
        if not (reference.is_file() and reference_part.is_file()):
            print(f"{name}: missing archived pair")
            missing += 1
            continue
        try:
            with TemporaryDirectory(prefix="check-wrapper-pairs-") as temp:
                part = Path(temp) / "input.part"
                formula, partition, converter = convert(
                    sources[name], part, timeout=60, rewrite_strict=False,
                )
                converters[converter] += 1
                expected_ins, expected_outs = read_part(reference_part)
                formula_path = "/dev/fd/3"
                expected = [b"acacia1x", b"-c", b"BOTH", b"-F", os.fsencode(formula_path), b"--ins",
                            os.fsencode(expected_ins), b"--outs", os.fsencode(expected_outs)]
                differences = []
                if formula.encode() != reference.read_bytes():
                    differences.append("formula bytes")
                if part.read_bytes() != reference_part.read_bytes():
                    differences.append("partition file bytes")
                actual = build_pair_command("acacia1x", "acacia1x", formula_path, *partition)
                if list(map(os.fsencode, actual)) != expected:
                    differences.append("Acacia v1 solver arguments")
                if differences:
                    print(f"{name}: {converter} mismatch in {', '.join(differences)}")
                    mismatched += 1
                else:
                    matched += 1
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            print(f"{name}: conversion or comparison failed: {error_message(error)}")
            failed += 1
    print(f"listed={len(names)} matched={matched} missing={missing} "
          f"mismatched={mismatched} failed={failed} converters={dict(converters)}")
    return int(matched != len(names))


if __name__ == "__main__":
    raise SystemExit(main())
