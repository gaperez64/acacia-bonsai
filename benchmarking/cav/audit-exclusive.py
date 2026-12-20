#!/usr/bin/env python3
"""Check Acacia verdicts that no campaign peer decided."""

import argparse
from collections import Counter
import csv
import os
from pathlib import Path
import re
import sys
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from benchlib import (  # noqa: E402
    SOLVED, classify_run, load_runtime_manifest, load_tool, observation_matches_series,
    run_process_group, run_systemd_scope,
)
from scope_memory import clean_memory_events, positive_oom, recorded_memory_events  # noqa: E402

coverage = load_tool("benchmarking/run-syntcomp26-coverage.py")
SET_NAMES = ("corpus", "rq6")
TOOL_NAMES = ("acacia", "ltlsynt", "checker")
STATUSES = ("confirmed", "corroborated", "contradicted", "unchecked")
DEFAULT_TIMEOUTS = {"synthesis_timeout_s": 300, "checker_timeout_s": 300, "ltlsynt_timeout_s": 600}
SPOT_FIELDS = tuple(f"{name}_spot_{field}" for name in TOOL_NAMES
                    for field in ("library", "release"))
UNAVAILABLE = "unavailable"
PENDING = "check pending"
MISSING_REASON = "not an exclusive candidate in this run"
# Bump when the checking method, its qualification, or its acceptance rules change.
CHECK_METHOD_VERSION = "audit-check-v2"
ACACIA_BINDING = ("acacia_sha256", "acacia_spot_library", "acacia_spot_release")
UNQUALIFIED_COLUMNS = [
    "set", "instance", "acacia_verdict", "cap_s", "method", "status", "reason", "tlsf_status",
    "tlsf_sha256",
    *(f"{name}_{field}" for name in TOOL_NAMES for field in ("version", "sha256")),
    "synthesis_seconds", "checker_seconds", "ltlsynt_seconds",
]
QUALIFIED_COLUMNS = [*UNQUALIFIED_COLUMNS, "checker_atom_name_control"]
SPOT_COLUMNS = [*QUALIFIED_COLUMNS, *SPOT_FIELDS]
COLUMNS = [*SPOT_COLUMNS, *DEFAULT_TIMEOUTS]


class CheckTimeout(ValueError):
    pass


def positive_seconds(value):
    seconds = int(value)
    if seconds <= 0:
        raise ValueError("timeout must be positive")
    return seconds


def read_audit(path):
    rows = {}
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="\t")
        legacy_columns = [column for column in UNQUALIFIED_COLUMNS if column != "tlsf_sha256"]
        if reader.fieldnames not in (COLUMNS, SPOT_COLUMNS, QUALIFIED_COLUMNS,
                                     UNQUALIFIED_COLUMNS, legacy_columns):
            raise ValueError(f"{path}: unexpected audit columns")
        for row in reader:
            key = row["set"], row["instance"]
            if (key in rows or row["status"] not in STATUSES
                    or None in row or None in row.values()):
                raise ValueError(f"{path}:{reader.line_num}: malformed audit row")
            try:
                # Older schemas used the original fixed caps.
                row.update({field: positive_seconds(row.get(field, default))
                            for field, default in DEFAULT_TIMEOUTS.items()})
            except ValueError as error:
                raise ValueError(f"{path}:{reader.line_num}: invalid audit timeout") from error
            rows[key] = row
    return rows


def decisions(path, *, acacia=False):
    """Keep the first decisive Acacia row by cap, or the peer's decisive IDs."""
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter="," if path.suffix == ".csv" else "\t")
        required = {"instance", "result", "cap_s"} if acacia else {"instance", "result"}
        if not required <= set(reader.fieldnames or []):
            raise ValueError(f"{path}: expected columns {', '.join(sorted(required))}")
        selected = {}
        for row in reader:
            instance = row["instance"]
            if not instance or None in row or None in row.values():
                raise ValueError(f"{path}:{reader.line_num}: malformed campaign row")
            if row["result"] in SOLVED:
                cap = int(row["cap_s"]) if acacia else 0
                if instance not in selected or cap < selected[instance][0]:
                    selected[instance] = (cap, row)
    return selected


def campaign_tlsf_digest(row, manifest):
    digest = row.get("tlsf_sha256")
    if manifest or row.get("series_digest"):
        if not observation_matches_series(row, manifest):
            raise ValueError("Acacia row has no matching verified series manifest")
        manifest_digest = manifest["inputs"][row["tlsf_file"]]
        if digest and digest != manifest_digest:
            raise ValueError("Acacia row and series manifest disagree on TLSF SHA-256")
        digest = manifest_digest
    if not digest:
        raise ValueError("campaign TLSF SHA-256 unavailable")
    return digest


def spot_identity(path, version):
    library = UNAVAILABLE
    try:
        run = run_process_group(["ldd", str(path)], 10, capture_bytes=True)
        if not run.timed_out and run.returncode == 0:
            match = re.search(r"^\s*libspot\.so(?:\.\S+)?\s+=>\s+(/[^\n]+?)\s+\(0x",
                              run.stdout, re.MULTILINE)
            if match:
                library = str(Path(match[1]).resolve())
                # The libtool SONAME does not encode the Spot release.
                package = Path(library).parent / "pkgconfig/libspot.pc"
                release = re.search(r"^Version:[ \t]*(\S+)", package.read_text(), re.MULTILINE)
                if release:
                    return library, release[1]
    except (OSError, UnicodeError):
        pass
    release = re.search(r"\(spot\)\s+(\S+)", version)
    return library, release[1] if release else UNAVAILABLE


def tool_metadata(binaries):
    metadata = {}
    for name, path in binaries.items():
        version = ""
        if name != "checker":
            try:
                metadata[f"{name}_sha256"] = coverage.sha256_file(path)
                run = run_process_group([str(path), "--version"], 10, capture_bytes=True)
                expected_exit = 2 if name == "acacia" else 0
                output = (run.stdout.strip() or run.stderr.strip()).splitlines()
                version = output[0] if not run.timed_out and run.returncode == expected_exit and output else (
                    f"version unavailable (exit {run.returncode})")
            except (OSError, coverage.CoverageError) as error:
                version = str(error)
            metadata[f"{name}_version"] = version
        library, release = spot_identity(path, version)
        metadata[f"{name}_spot_library"] = library
        metadata[f"{name}_spot_release"] = release
    return metadata


def run_check(row, phase, command, out, *, env=None):
    if sys.platform != "linux":
        raise ValueError("systemd scopes require Linux")
    cap = row[f"{phase}_timeout_s"]
    run = run_systemd_scope(command, cap, "8G", "0", env=env,
                            unit_prefix="acacia-exclusive-audit", scratch_root=out,
                            capture_bytes=True)
    row[f"{phase}_seconds"] = f"{run.seconds:.6f}"
    if run.timed_out:
        raise CheckTimeout(f"{phase} timed out at {cap} s")
    events = recorded_memory_events(run.scope_memory_events)
    if run.resource_limited or positive_oom(events):
        raise ValueError(f"{phase} exceeded the scope memory limit")
    if not clean_memory_events(events):
        reason = run.scope_memory_events_missing_reason or "invalid memory events"
        raise ValueError(f"{phase} scope memory evidence unavailable ({reason}, {diagnostic(run)})")
    return run


def diagnostic(run):
    output = " ".join((run.stderr.strip() or run.stdout.strip()).split())[:500]
    return f"exit {run.returncode}" + (f" ({output})" if output else "")


def check_controller(row, checker, spec, controller, out):
    return run_check(row, "checker", [str(checker), str(spec), str(controller)], out)


def checker_control_error(checker, timeout):
    spec = Path(__file__).resolve().parents[2] / "tests/fixtures/spot-atom-names.tlsf"
    try:
        with TemporaryDirectory(prefix="atom-name-control-") as directory:
            out = Path(directory)
            controller = out / "controller.aag"
            # The output named TRUE stays low even when both inputs are high.
            controller.write_text("aag 2 2 0 1 0\n2\n4\n0\ni0 freq\ni1 m\no0 true\nc\n")
            run = check_controller({"checker_timeout_s": timeout}, checker, spec, controller, out)
    except (OSError, ValueError, RuntimeError, coverage.CoverageError) as error:
        return error
    if (run.returncode, run.stdout.strip()) != (1, "failed_verification"):
        return ValueError(f"checker failed the atom-name negative control ({diagnostic(run)})")
    return None


def check(row, spec, binaries, out):
    if row["acacia_verdict"] == "UNREALIZABLE":
        if not row.get("ltlsynt_sha256"):
            raise ValueError("cannot hash ltlsynt")
        env = dict(os.environ)
        env.pop("SPOT_TLSF_PARSER", None)
        run = run_check(row, "ltlsynt", [str(binaries["ltlsynt"]), "--tlsf", str(spec),
                                        "--realizability"], out, env=env)
        verdict = run.stdout.strip()
        if verdict not in SOLVED or classify_run(run, "ltlsynt", cav_front=True) != verdict:
            raise ValueError(f"ltlsynt did not give a usable verdict ({diagnostic(run)})")
        return ("corroborated" if verdict == "UNREALIZABLE" else "contradicted"), verdict

    if not row.get("acacia_sha256"):
        raise ValueError("cannot hash acacia")
    with TemporaryDirectory(prefix="controller-", dir=out) as directory:
        controller = Path(directory) / "controller.aag"
        run = run_check(row, "synthesis", [str(binaries["acacia"]), "-T", str(spec),
                                           "-s", str(controller)], out)
        if classify_run(run) != "REALIZABLE":
            raise ValueError(f"synthesis did not succeed ({diagnostic(run)})")
        if not controller.is_file() or controller.stat().st_size == 0:
            raise ValueError("synthesis did not write a controller")
        run = check_controller(row, binaries["checker"], spec, controller, out)
        reply = (run.returncode, run.stdout.strip())
        if reply == (0, "verified"):
            acacia_spot = row["acacia_spot_release"]
            checker_spot = row["checker_spot_release"]
            if UNAVAILABLE in (acacia_spot, checker_spot):
                return "corroborated", "verified (distinct Spot releases could not be established)"
            if (acacia_spot == checker_spot
                    or row["acacia_spot_library"] == row["checker_spot_library"] != UNAVAILABLE):
                return "corroborated", "verified (same Spot release or library)"
            return "confirmed", "verified"
        if reply == (1, "failed_verification"):
            return "unchecked", f"failed_verification ({diagnostic(run)})"
        if reply == (3, "verify_unsupported"):
            return "unchecked", f"verify_unsupported ({diagnostic(run)})"
        raise ValueError(f"controller checker failed ({diagnostic(run)})")


def write_reports(output, rows, metadata, missing):
    coverage.atomic_write_tsv(output, COLUMNS, list(rows.values()))
    fields = (*SPOT_FIELDS, *DEFAULT_TIMEOUTS)
    missing_counts = Counter(name for name, _ in missing)
    summary = []
    for name in SET_NAMES:
        group = [row for key, row in rows.items() if key not in missing and row["set"] == name]
        counts = Counter(row["status"] for row in group)
        summary.append({
            "set": name, "checked": sum(counts[status] for status in STATUSES if status != "unchecked"),
            **{status: counts[status] for status in STATUSES},
            "missing": missing_counts[name],
            **{field: " | ".join(map(str, sorted({row[field] for row in group}))) if group else metadata[field]
               for field in fields},
        })
    summary.extend({field: row[field] for field in ("set", "instance", "reason", *fields)}
                   for key, row in rows.items() if key not in missing and row["status"] == "unchecked")
    summary.extend({"set": name, "instance": instance, "missing": 1, "reason": MISSING_REASON}
                   for name, instance in sorted(missing))
    coverage.atomic_write_tsv(output.with_name("summary.tsv"),
                              ["set", "checked", *STATUSES, "missing", *fields, "instance", "reason"],
                              summary)


def audit(args):
    out = args.out.resolve()
    output = out / "audit.tsv"
    selector = args.only_unchecked_from
    requested = None
    if selector:
        resolved_selector = selector.resolve()
        for report in (output, output.with_name("summary.tsv")):
            if (resolved_selector == report.resolve()
                    or (report.exists() and selector.exists() and selector.samefile(report))):
                raise ValueError(f"--only-unchecked-from aliases the output {report.name}: {report}")
        requested = {key for key, row in read_audit(selector).items() if row["status"] == "unchecked"}
    previous = read_audit(output) if output.exists() else {}
    if requested is not None:
        if outside := sorted(previous.keys() - requested):
            keys = ", ".join("/".join(key) for key in outside)
            raise ValueError(f"filtered resume has output keys outside the selection: {keys}")

    candidates = {}
    maps = {}
    manifests = {}
    for name, peers in (
        ("corpus", [args.ltlsynt_corpus, *args.archived_semml, *args.archived_acacia_v1]),
        ("rq6", [args.ltlsynt_rq6, args.semml_rq6, args.acacia_v1_rq6]),
    ):
        peer_ids = set().union(*(decisions(path) for path in peers))
        campaign = getattr(args, f"acacia_{name}")
        acacia = decisions(campaign, acacia=True)
        manifests[name] = load_runtime_manifest(campaign)
        candidates.update({(name, instance): acacia[instance]
                           for instance in sorted(acacia.keys() - peer_ids)})
        maps[name] = coverage.read_tlsf_map(getattr(args, f"{name}_map"))

    missing = set()
    if requested is not None:
        missing = requested - candidates.keys()
        candidates = {key: candidate for key, candidate in candidates.items() if key in requested}

    binaries = {name: getattr(args, name).resolve() for name in TOOL_NAMES}
    metadata = {**dict.fromkeys(SPOT_FIELDS, UNAVAILABLE),
                **{field: getattr(args, field) for field in DEFAULT_TIMEOUTS}}
    rows = {
        (name, instance): {"set": name, "instance": instance, "acacia_verdict": campaign["result"],
                           "cap_s": str(cap), "status": "unchecked", "reason": PENDING, **metadata}
        for (name, instance), (cap, campaign) in candidates.items()
    }
    for name, instance in sorted(missing):
        print(f"MISSING {name}/{instance}: {MISSING_REASON}", file=sys.stderr)
        rows[name, instance] = {"set": name, "instance": instance, "status": "unchecked",
                                "reason": MISSING_REASON, **metadata}
    contradiction = None
    # Defer replacing saved evidence until its reuse decisions finish.
    publish_reports = not previous
    invalidated = set(missing)
    try:
        metadata.update(tool_metadata(binaries))
        for row in rows.values():
            row.update(metadata)
        if publish_reports:
            write_reports(output, rows, metadata, missing)

        checker_binding = {}
        checker_error = None
        saved_cap_errors = {}
        if any(rows[key]["acacia_verdict"] == "REALIZABLE" for key in candidates):
            try:
                checker_binding = {
                    "checker_sha256": coverage.sha256_file(binaries["checker"]),
                    "checker_version": CHECK_METHOD_VERSION,
                    "checker_atom_name_control": "passed",
                    "checker_spot_library": metadata["checker_spot_library"],
                    "checker_spot_release": metadata["checker_spot_release"],
                }
            except (OSError, coverage.CoverageError) as error:
                checker_error = error
            else:
                checker_error = checker_control_error(binaries["checker"], args.checker_timeout_s)
        pending = {}
        for key, (_, campaign) in candidates.items():
            name, instance = key
            row = rows[key]
            controller = row["acacia_verdict"] == "REALIZABLE"
            if controller and checker_error is None:
                row.update(checker_binding)
            try:
                source = maps[name].get(instance)
                if not source:
                    raise ValueError("instance missing from TLSF map")
                spec = (getattr(args, f"{name}_tlsf_dir") / source).resolve()
                digest = coverage.sha256_file(spec)
                row["tlsf_sha256"] = digest
                recorded_source = campaign.get("tlsf_file")
                if recorded_source and recorded_source != source:
                    raise ValueError(f"TLSF map disagrees with Acacia's recorded source {recorded_source}")
                if digest != campaign_tlsf_digest(campaign, manifests[name]):
                    raise ValueError("TLSF SHA-256 disagrees with Acacia's recorded digest")
                row["tlsf_status"] = coverage.tlsf_status(spec) or ""
            except (OSError, ValueError, RuntimeError, coverage.CoverageError) as error:
                row["reason"] = str(error)
                invalidated.add(key)
                continue
            # Rows without a completed attempt have no method and are eligible on resume.
            saved = previous.get(key, {})
            binding = checker_binding.copy() if controller else {
                field: row.get(field) for field in ("ltlsynt_sha256", "ltlsynt_spot_library", "ltlsynt_spot_release")
            }
            if saved.get("status") == "unchecked":
                attempt_fields = (*DEFAULT_TIMEOUTS, *ACACIA_BINDING) if controller else DEFAULT_TIMEOUTS
                binding.update({field: row.get(field) for field in attempt_fields})
            reusable = (saved.get("method") and saved.get("tlsf_sha256") == digest
                        and saved["acacia_verdict"] == row["acacia_verdict"]
                        and all(saved.get(field) == value for field, value in binding.items()))
            if reusable and controller and checker_error is not None:
                reusable = False
                saved_cap = saved["checker_timeout_s"]
                if (isinstance(checker_error, CheckTimeout) and saved_cap > args.checker_timeout_s
                        and saved["status"] in ("confirmed", "corroborated")):
                    if saved_cap not in saved_cap_errors:
                        saved_cap_errors[saved_cap] = checker_control_error(binaries["checker"], saved_cap)
                    reusable = saved_cap_errors[saved_cap] is None
            if reusable:
                unused = "ltlsynt" if controller else "checker"
                rows[key] = {**saved, "cap_s": row["cap_s"],
                             **{field: metadata[field] for field in SPOT_FIELDS
                                if field.startswith(f"{unused}_")}}
                continue
            invalidated.add(key)
            if controller and checker_error is not None:
                row["reason"] = f"checker qualification failed: {checker_error}"
            else:
                pending[key] = spec

        publish_reports = True
        contradiction = next((key for key, row in rows.items() if row["status"] == "contradicted"), None)
        for key, spec in pending.items():
            row = rows[key].copy()
            if contradiction:
                row["reason"] = f"audit stopped after contradiction on {'/'.join(contradiction)}"
            else:
                row["method"] = (
                    "controller-check" if row["acacia_verdict"] == "REALIZABLE" else "ltlsynt"
                )
                try:
                    row["status"], row["reason"] = check(row, spec, binaries, out)
                except (OSError, ValueError, RuntimeError, coverage.CoverageError) as error:
                    row["reason"] = str(error)
            rows[key] = row
            coverage.atomic_write_tsv(output, COLUMNS, list(rows.values()))
            if row["status"] == "contradicted":
                contradiction = key
                print(f"CONTRADICTED {'/'.join(key)}: {row['reason']}", file=sys.stderr, flush=True)
    except (KeyboardInterrupt, SystemExit):
        for row in rows.values():
            if row["reason"] == PENDING:
                row["reason"] = "audit interrupted before check completed"
        if not publish_reports and (replaced := previous.keys() & invalidated):
            # Publish known invalidations while retaining saved evidence for retry.
            saved_defaults = dict.fromkeys(SPOT_FIELDS, UNAVAILABLE)
            partial = {key: rows[key] if key in replaced else {**saved_defaults, **saved}
                       for key, saved in previous.items()}
            write_reports(output, partial, metadata, missing & partial.keys())
        raise
    finally:
        if publish_reports:
            write_reports(output, rows, metadata, missing)
    if contradiction:
        print(f"Audit stopped on contradiction at {'/'.join(contradiction)}", file=sys.stderr)
    return int(bool(missing or contradiction) or any(not row.get("method") for row in rows.values()))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "acacia-corpus", "acacia-rq6", "ltlsynt-corpus", "ltlsynt-rq6", "semml-rq6",
        "acacia-v1-rq6", "corpus-map", "corpus-tlsf-dir", "rq6-map", "rq6-tlsf-dir",
        *TOOL_NAMES, "out",
    ):
        parser.add_argument(f"--{name}", type=Path, required=True)
    for name in ("archived-semml", "archived-acacia-v1"):
        parser.add_argument(f"--{name}", type=Path, nargs="+", required=True,
                            help="archived corpus series, including every cap table")
    for field, default in DEFAULT_TIMEOUTS.items():
        option = field.removesuffix("_s").replace("_", "-")
        parser.add_argument(f"--{option}", dest=field, type=positive_seconds, default=default,
                            metavar="SECONDS", help=f"wall-clock limit in seconds (default: {default})")
    parser.add_argument("--only-unchecked-from", type=Path, metavar="AUDIT_TSV",
                        help="restrict to instances marked unchecked in a previous audit.tsv")
    try:
        return audit(parser.parse_args(argv))
    except (OSError, ValueError, coverage.CoverageError) as error:
        parser.error(str(error))


if __name__ == "__main__":
    raise SystemExit(main())
