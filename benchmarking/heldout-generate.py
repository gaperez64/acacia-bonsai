#!/usr/bin/env python3
"""Generate the CAV RQ6 held-out TLSF sets from the full SYNTCOMP 2026 release."""

import argparse
from collections import Counter, defaultdict
import csv
from dataclasses import dataclass
from hashlib import sha256
import os
from pathlib import Path
import random
import re
import shlex
import subprocess
from tempfile import TemporaryDirectory

import benchlib


ROOT = Path(__file__).resolve().parents[1]
CORPUS_MANIFEST = ROOT / "tests/suites/benchmarks/tlsf-manifest.tsv"
SYFCO, RANDLTL, LTLFILT = "syfco", "randltl", "ltlfilt"
SYFCO_VERSION = "SyFCo (v1.2.1.2)"
SPOT_VERSION = "2.16.3"
TOOL_TIMEOUT = 60
LTL_KEY_TIMEOUT = 600
RETRY_FLAGS = ("-pxo", "-ng", "-nf")
SEED = 20261210
SIZES = (10, 15, 20, 25, 30)
TOKEN = re.compile(
    r'"(?:\\.|[^"\\])*"|/\*.*?\*/|//[^\n]*|[\w\'@]+|<->|->|&&|\|\||[=!<>]=|[^\s]',
    re.S,
)


@dataclass
class Candidate:
    path: str
    content: str
    group: str
    parameters: str
    command: str
    guarantee: str = ""
    status: str = "kept"
    reason: str = ""
    syfco_retry: str = ""
    ltl_unresolved: str = ""
    spot_equivalence: str = ""


@dataclass
class Family:
    size: int
    names: str
    observed: str
    rule: str = ""
    generated: str = ""


def run(tool, *args, data=None, timeout=TOOL_TIMEOUT):
    return subprocess.run(
        [tool, *args], input=data, capture_output=True, timeout=timeout,
        env={**os.environ, "LC_ALL": "C"}, check=True,
    ).stdout


def error_text(error):
    message = " ".join(error.stderr.decode(errors="replace").split())
    return f"exit {error.returncode}" + (f": {message[:240]}" if message else "")


def normalized(tokens):
    return sha256(" ".join(tokens).encode()).hexdigest()


def scan(content):
    return [match for match in TOKEN.finditer(content) if not match[0].startswith(("//", "/*"))]


def corpus_and_families(corpus, entries):
    snapshot = []
    hashes = {}
    families = defaultdict(list)
    for entry in entries:
        path = corpus / entry.instance
        data = path.read_bytes()
        if sha256(data).hexdigest() != entry.sha256:
            raise ValueError(f"{path}: SHA-256 differs from the corpus manifest")
        snapshot.append((path.name, data))
        content = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        matches = scan(content)
        tokens = [match[0] for match in matches]
        hashes.setdefault(normalized(tokens), path.name)
        if "GLOBAL" not in tokens or "PARAMETERS" not in tokens:
            continue
        start = tokens.index("PARAMETERS", tokens.index("GLOBAL")) + 2
        end = tokens.index("}", start)
        names, values, spans = [], [], []
        for i in range(start, end, 4):
            name, equals, value, semicolon = tokens[i:min(i + 4, end)]
            if equals != "=" or semicolon != ";" or not value.isdecimal():
                raise ValueError(f"{path.name}: expected an integer parameter assignment")
            names.append(name)
            values.append(int(value))
            spans.append(matches[i + 2].span())
            tokens[i + 2] = "_"
        families[normalized(tokens)].append((tuple(values), path, names, spans, content))
    return snapshot, hashes, families


def scale_up(families):
    candidates = []
    details = {}
    for members in families.values():
        values, template, names, spans, content = max(members, key=lambda row: (row[0], row[1].name))
        observed = sorted({row[0] for row in members})
        family = template.stem
        show = str if len(names) > 1 else lambda row: str(row[0])
        detail = details[family] = Family(len(members), ", ".join(names),
                                          ", ".join(map(show, observed)))
        # A tuple is the unique greatest point exactly when it reaches every column maximum.
        tail = []
        for end in range(len(observed), max(0, len(observed) - 3), -1):
            point = observed[end - 1]
            if point != tuple(map(max, zip(*observed[:end]))):
                break
            tail.append(point)
        if len(observed) < 2:
            detail.rule = "Excluded (fewer than two distinct tuples)"
            continue
        if len(tail) < 2:
            detail.rule = ("Excluded (no tuple reaches all parameter maxima)" if not tail
                           else "Excluded (no greatest tuple below the maximum)")
            continue
        steps = tuple(last - prev for last, prev in zip(*tail[:2]))
        varying = [i for i, column in enumerate(zip(*observed)) if len(set(column)) > 1]
        if any(steps[i] == 0 for i in varying):
            detail.rule = "Excluded (last step leaves a varying parameter fixed)"
            continue
        double = len(tail) == 3 and all(
            tail[0][i] == 2 * tail[1][i] == 4 * tail[2][i] for i in varying
        )
        detail.rule = "Double varying parameters" if double else f"Add {show(steps)}"
        generated = []
        for _ in range(3):
            values = tuple(2 * value if double and step else value + step
                           for value, step in zip(values, steps))
            generated.append(show(values))
            parameters = ",".join(f"{name}={value}" for name, value in zip(names, values))
            updated = content
            for (left, right), value in reversed(list(zip(spans, values))):
                updated = updated[:left] + str(value) + updated[right:]
            candidates.append(Candidate(
                f"h1/{family}--{parameters}.tlsf", updated, family, parameters,
                "python3 benchmarking/heldout-generate.py",
            ))
        detail.generated = ", ".join(generated)
    return candidates, details


def random_specs():
    rng = random.Random(SEED)
    for size in SIZES:
        draws = [(rng.randint(2, 4), rng.randint(2, 4)) for _ in range(100)]
        streams = {}
        for arity, count in sorted(Counter(ni + no for ni, no in draws).items()):
            args = [f"--seed={SEED}", f"--tree-size={size}", f"--formulas={count}",
                    "--allow-dups", "--simplify=0",
                    *(f"p{i}" for i in range(arity))]
            render = ["--unabbreviate=e^", "--spin", "--full-parentheses", "-F", "-"]
            formulas = run(LTLFILT, *render, data=run(RANDLTL, *args)).decode().splitlines()
            if len(formulas) != count:
                raise ValueError(f"randltl returned {len(formulas)} of {count} formulas")
            command = shlex.join([RANDLTL, *args]) + " | " + shlex.join([LTLFILT, *render])
            streams[arity] = enumerate(formulas, 1), command
        for index, (ni, no) in enumerate(draws, 1):
            ins, outs = [f"i{i}" for i in range(ni)], [f"o{i}" for i in range(no)]
            signals = ins + outs
            formulas, command = streams[ni + no]
            draw, formula = next(formulas)
            formula = re.sub(r"\bp(\d+)\b", lambda match: signals[int(match[1])], formula)
            formula = re.sub(r"\bV\b", "R", formula.replace("[]", "G ").replace("<>", "F "))
            stem = f"size{size}-{index:03d}"
            yield Candidate(
                f"h2/{stem}.tlsf",
                f'INFO {{\n  TITLE: "H2 {stem}"\n  DESCRIPTION: "Spot randltl"\n'
                f'  SEMANTICS: Mealy\n  TARGET: Mealy\n}}\n'
                f'MAIN {{\n  INPUTS {{ {"; ".join(ins)}; }}\n'
                f'  OUTPUTS {{ {"; ".join(outs)}; }}\n  GUARANTEES {{ {formula}; }}\n}}\n',
                str(size), f"inputs={ni},outputs={no},draw={draw}", command, guarantee=formula,
            )


def partition(part):
    ins, outs = part.read_text().splitlines()
    return tuple(sorted(ins.split()[1:])), tuple(sorted(outs.split()[1:]))


def expand(content, part, retry=False):
    part.unlink(missing_ok=True)
    args = ("-f", "ltl", "-m", "fully", "--part-file", str(part), "-in")
    try:
        return run(SYFCO, *args, data=content), False
    except subprocess.CalledProcessError as error:
        if not retry or b'"strong next"' not in error.stderr:
            raise
        return run(SYFCO, *args, *RETRY_FLAGS, data=content), True


def simplify(formulas, timeout=TOOL_TIMEOUT):
    data = b"".join(formula if formula.endswith(b"\n") else formula + b"\n" for formula in formulas)
    lines = run(LTLFILT, "--simplify", "-F", "-", data=data, timeout=timeout).splitlines()
    if len(lines) != len(formulas):
        raise ValueError("ltlfilt did not return one simplification per formula")
    return lines


def exclude_unresolved(case, reason):
    case.ltl_unresolved = ". ".join(filter(None, (case.ltl_unresolved, reason)))
    if case.status == "kept":
        case.status, case.reason = "excluded", reason


def compare_ltl_keys(corpus, cases):
    references = [formula for _, formula in corpus]
    for case, formula in cases:
        # A common Spot process gives both sides the same operand ordering.
        try:
            forms = simplify([*references, formula], timeout=LTL_KEY_TIMEOUT)
        except subprocess.TimeoutExpired:
            reason = f"Spot I/O partition timed out ({LTL_KEY_TIMEOUT} s)"
            print(f"{reason} for {case.path} ({len(corpus)} corpus entries)", flush=True)
            exclude_unresolved(case, reason)
            continue
        for (name, _), form in zip(corpus, forms[:-1]):
            if form == forms[-1]:
                case.status, case.reason = "excluded", f"simplified LTL and I/O match {name}"
                break


def screen(candidates, snapshot, hashes, part):
    groups = defaultdict(list)
    for case in candidates:
        match = hashes.get(normalized(match[0] for match in scan(case.content)))
        if match:
            case.status, case.reason = "excluded", f"normalized TLSF matches {match}"
            continue
        h1 = case.path.startswith("h1/")
        try:
            formula, retried = expand(case.content.encode(), part, retry=not h1)
        except subprocess.TimeoutExpired:
            exclude_unresolved(case, f"candidate SyFCo expansion timed out ({TOOL_TIMEOUT} s)")
            continue
        except subprocess.CalledProcessError as error:
            if not h1:
                raise ValueError(f"{case.path}: syfco {error_text(error)}") from error
            case.status, case.reason = "dropped", f"syfco {error_text(error)}"
            continue
        if retried:
            case.syfco_retry = " ".join(RETRY_FLAGS)
            run(LTLFILT, f"--equivalent-to={case.guarantee}", "-F", "-", data=formula)
            case.spot_equivalence = "ltlfilt --equivalent-to (TLSF guarantee vs. expansion) passed"
        if h1 and len(formula) > 1_000_000:
            case.status, case.reason = "dropped", f"expanded LTL is {len(formula)} bytes (> 1 MB)"
            continue
        groups[partition(part)].append((case, formula))

    reference = defaultdict(list)
    corpus_retries, corpus_timeouts = [], []
    for index, (name, data) in enumerate(snapshot, 1):
        try:
            formula, retried = expand(data, part, retry=True)
        except subprocess.TimeoutExpired:
            corpus_timeouts.append(name)
            continue
        except subprocess.CalledProcessError as error:
            raise ValueError(f"{name}: syfco {error_text(error)}") from error
        if retried:
            corpus_retries.append(name)
        key = partition(part)
        if key in groups:
            reference[key].append((name, formula))
        if index % 250 == 0:
            print(f"Expanded {index}/{len(snapshot)} corpus entries", flush=True)

    for key, cases in groups.items():
        corpus = reference[key]
        if corpus:
            compare_ltl_keys(corpus, cases)
        if corpus_timeouts:
            reason = "corpus SyFCo expansion timed out for " + ", ".join(corpus_timeouts)
            for case, _ in cases:
                exclude_unresolved(case, reason)
    return corpus_retries


def mark_trivial(candidates):
    cases = [case for case in candidates if case.guarantee]
    for case, form in zip(cases, simplify([case.guarantee.encode() for case in cases])):
        if form in (b"0", b"1"):
            reason = "simplifies to " + ("true" if form == b"1" else "false")
            if case.status == "excluded":
                case.reason += f". Also {reason}."
            else:
                case.status, case.reason = "trivial-marked", reason


def sample_h1(candidates):
    strata = defaultdict(list)
    for case in candidates:
        if case.path.startswith("h1/") and case.status == "kept":
            strata[case.group].append(case)
    total = sum(map(len, strata.values()))
    if total <= 400:
        return f"H1 sampling was unnecessary with {total} eligible instances."
    quotas = {group: divmod(400 * len(cases), total) for group, cases in strata.items()}
    seats = 400 - sum(quota for quota, _ in quotas.values())
    extra = set(sorted(quotas, key=lambda group: (-quotas[group][1], group))[:seats])
    rng = random.Random(SEED)
    for group, cases in sorted(strata.items()):
        selected = rng.sample(range(len(cases)), quotas[group][0] + (group in extra))
        for index, case in enumerate(cases):
            if index not in selected:
                case.status, case.reason = "dropped", "not selected by family-stratified sampling"
    return f"H1 sampling retained 400 of {total} eligible instances with seed {SEED}."


def require_clean_output(output):
    if (output.exists() or output.is_symlink()) and (
        not output.is_dir() or any(output.iterdir())
    ):
        raise ValueError(f"output must be a new or empty directory: {output}")


def write_set(output, candidates, families, versions, sampling, corpus_digest, corpus_retries):
    require_clean_output(output)
    output.mkdir(parents=True, exist_ok=True)
    for name in ("h1", "h2"):
        (output / name).mkdir()
    for case in candidates:
        if case.status in ("kept", "trivial-marked"):
            (output / case.path).write_bytes(case.content.encode())

    counts = defaultdict(Counter)
    unresolved = Counter()
    with (output / "manifest.tsv").open("w", newline="") as file:
        manifest = csv.writer(file, delimiter="\t", lineterminator="\n")
        manifest.writerow(["path", "sha256", "set", "family_or_tree_size", "parameters",
                           "generator_command", "seed", "status", "reason", "progression",
                           "syfco_version", "randltl_version", "ltlfilt_version",
                           "corpus_manifest_sha256", "syfco_retry", "ltl_unresolved",
                           "observed_values", "spot_equivalence"])
        for case in candidates:
            name = case.path.split("/")[0]
            family = families.get(case.group) if name == "h1" else None
            counts[name, case.group][case.status] += 1
            if case.ltl_unresolved:
                unresolved[name, case.group] += 1
            manifest.writerow([case.path, sha256(case.content.encode()).hexdigest(), name, case.group,
                               case.parameters, case.command, SEED, case.status, case.reason,
                               family.rule if family else "", *versions, corpus_digest, case.syfco_retry,
                               case.ltl_unresolved,
                               family.observed if family else "",
                               case.spot_equivalence])
    unresolved_h1 = sum(unresolved["h1", family] for family in families)
    unresolved_h2 = sum(unresolved["h2", str(size)] for size in SIZES)

    # Keep the frozen set's README wording byte-for-byte. See REPORT-heldout-gen.md for replay.
    lines = [
        "# CAV RQ6 held-out evaluation sets", "",
        "Regenerate from the worktree root with `python3 benchmarking/heldout-generate.py`.",
        "The output directory must be new or empty. Use `--output DIR` to choose a",
        "different destination.", "",
        "## Inputs and tools", "",
        "The reference corpus is the full 1,586-file SYNTCOMP 2026 release listed in",
        "`tests/suites/benchmarks/tlsf-manifest.tsv`. The generator verifies each file's",
        "SHA-256 and uses the release for H1 family discovery, observed tuples and both",
        "leakage checks.",
        f"Corpus manifest SHA-256 is `{corpus_digest}`.", "",
        "Use `--tlsf-corpus DIR`, `ACACIA_TLSF_CORPUS`, or the repository's recorded",
        "corpus pointer. See `benchmarking/README.md` for corpus materialization.",
        "Put SyFCo 1.2.1.2 and the Spot 2.16.3 binaries on `PATH` and configure the",
        "library search path if needed. The generator checks all three versions and runs tools",
        f"serially. LTL-key comparisons of SyFCo expansions have a {LTL_KEY_TIMEOUT}-second",
        f"timeout per invocation. All other calls have a {TOOL_TIMEOUT}-second timeout.", "",
        *(f"- {version}" for version in versions), "",
        "## Generation and screening", "",
        "- TLSF normalization strips the UTF-8 BOM, comments and inter-token whitespace,",
        "  preserves quoted strings, and joins tokens with a single space before SHA-256.",
        "  The manifest SHA-256 is over the generated TLSF bytes.",
        "- H1 family keys use normalized TLSF with parameter values masked. Sort distinct",
        "  tuples lexicographically in declaration order. A consistent direction requires",
        "  the last tuple to reach every coordinate maximum and the penultimate tuple to",
        "  reach every maximum among the remaining tuples. The last step must increase",
        "  every varying parameter. Families without such a step are excluded.",
        "- Start at the last tuple. Double the varying parameters only when the last",
        "  three tuples each reach every remaining coordinate maximum in turn and show",
        "  two consecutive doublings on every varying axis. Otherwise add the last step.",
        "  Repeat three times. The H1 table lists all corpus tuples in declaration order",
        "  and the three generated tuples before screening.",
        "- H1 drops SyFCo failures and expanded LTL above 1,000,000 bytes. The cap of 400",
        "  allocates slots proportionally by family using largest remainders, then samples",
        f"  within each family with Python RNG seed {SEED}. {sampling}",
        "- H2 draws inputs and outputs independently and uniformly from 2 through 4 with",
        f"  Python RNG seed {SEED}. It requests 100 formulas per tree size, batching",
        f"  by total signal count. Each randltl call uses seed {SEED} and permits",
        "  duplicate draws. The manifest draw is the one-based line in that call's output.",
        "  Propositions are renamed in order to inputs and then outputs. Tree sizes",
        "  are the requested sizes before Spot's mandatory simplifications. Spot expands",
        "  equivalences and XORs before printing Spin syntax, then converts it to TLSF notation.",
        "  This avoids a SyFCo conversion error for negated equivalences.",
        "- Both sets exclude normalized TLSF matches or matching formulas from",
        "  `syfco -f ltl -m fully` followed by `ltlfilt --simplify`. The LTL key",
        "  includes the separately sorted expanded input and output names. Only",
        "  matching partitions need corpus simplification. Spot processes the untouched",
        "  SyFCo expansions together for consistent operand ordering. If a batch times out,",
        "  each candidate is compared separately with all references in its partition.",
        "  A timeout on that individual invocation leaves the candidate unresolved and",
        "  excludes it. A corpus expansion timeout leaves its I/O unknown and affects",
        "  every candidate awaiting the LTL check.",
        f"  Unresolved candidates in this run were {unresolved_h1} in H1 and {unresolved_h2} in H2.",
        "- H2 applies `ltlfilt --simplify` directly to the generated guarantees to mark",
        "  true and false results. Those cases stay on disk when they pass corpus screening.",
        "  The table reports the formula filter. The results stage also filters cases",
        "  that every tool decides in under 0.1 seconds.",
        "- The manifest records every candidate, including the would-be path and byte",
        "  hash for drops and exclusions. The `ltl_unresolved` column records timeouts.",
        "- If SyFCo rejects strong next in a corpus or H2 input, retry with `-pxo -ng -nf`.",
        "  For each H2 retry, Spot's `ltlfilt --equivalent-to` checks that the SyFCo expansion",
        "  is equivalent to the written guarantee. The manifest records the flags and",
        "  the check in `syfco_retry` and `spot_equivalence`.",
        f"  This run retried {len(corpus_retries)} corpus files and "
        f"{sum(bool(case.syfco_retry) for case in candidates)} candidates.",
        *(["  Corpus files were " + ", ".join(f"`{name}`" for name in corpus_retries) + "."]
          if corpus_retries else []), "",
        "## H1 counts", "",
        "| Family (corpus template stem) | Corpus | Parameters | Observed values | Rule | Generated values | Generated | Dropped | Excluded | Unresolved | Kept |",
        "| --- | ---: | --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    h1, h2 = Counter(), Counter()
    for family, detail in sorted(families.items()):
        count = counts["h1", family]
        h1.update(count)
        lines.append(f"| {family} | {detail.size} | {detail.names} | {detail.observed} | "
                     f"{detail.rule} | {detail.generated} | {sum(count.values())} | "
                     f"{count['dropped']} | {count['excluded']} | {unresolved['h1', family]} | {count['kept']} |")
    eligible = sum(bool(detail.generated) for detail in families.values())
    lines.extend([
        f"| **Total ({eligible} families generated, {len(families) - eligible} excluded)** | "
        f"{sum(detail.size for detail in families.values())} | | | | | "
        f"{sum(h1.values())} | {h1['dropped']} | {h1['excluded']} | {unresolved_h1} | {h1['kept']} |", "",
        "## H2 counts", "",
        "| Tree size | Generated | Excluded | Before formula filter | Trivial-marked | After formula filter |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
    ])
    for size in SIZES:
        count = counts["h2", str(size)]
        h2.update(count)
        before = count["kept"] + count["trivial-marked"]
        lines.append(f"| {size} | {sum(count.values())} | {count['excluded']} | "
                     f"{before} | {count['trivial-marked']} | {count['kept']} |")
    before = h2["kept"] + h2["trivial-marked"]
    lines.append(f"| **Total** | {sum(h2.values())} | {h2['excluded']} | "
                 f"{before} | {h2['trivial-marked']} | {h2['kept']} |")
    (output / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"H1 ({eligible}/{len(families)} families generated): {dict(h1)}; H2: {dict(h2)}; "
          f"unresolved H1={unresolved_h1}, H2={unresolved_h2}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, metavar="DIR",
                        help="write the set to a new or empty directory")
    parser.add_argument("--tlsf-corpus", type=Path)
    args = parser.parse_args()
    try:
        require_clean_output(args.output)
    except ValueError as error:
        parser.error(str(error))
    corpus = benchlib.tlsf_corpus_dir(args.tlsf_corpus)
    if corpus is None:
        parser.error("locate the full release with --tlsf-corpus or ACACIA_TLSF_CORPUS")
    versions = [Path(run(tool, "--version").decode().splitlines()[0]).name
                for tool in (SYFCO, RANDLTL, LTLFILT)]
    if versions[0] != SYFCO_VERSION:
        parser.error(f"{SYFCO} requires {SYFCO_VERSION}, found {versions[0]}")
    for tool, version in zip((RANDLTL, LTLFILT), versions[1:]):
        if version != f"{tool} (spot) {SPOT_VERSION}":
            parser.error(f"{tool} requires Spot {SPOT_VERSION}, found {version}")
    entries = benchlib.load_tool("benchmarking/syntcomp-corpus.py").load_manifest(CORPUS_MANIFEST)
    if len(entries) != 1586:
        raise ValueError(f"expected 1,586 SYNTCOMP 2026 entries, found {len(entries)}")
    corpus_digest = sha256(CORPUS_MANIFEST.read_bytes()).hexdigest()
    snapshot, hashes, families = corpus_and_families(corpus, entries)
    candidates, details = scale_up(families)
    candidates.extend(random_specs())
    print(f"Generated {len(candidates)} candidates from {len(families)} H1 families "
          f"and {len(SIZES)} H2 tree sizes", flush=True)
    with TemporaryDirectory() as work:
        retries = screen(candidates, snapshot, hashes, Path(work) / "spec.part")
    mark_trivial(candidates)
    sampling = sample_h1(candidates)
    write_set(args.output, candidates, details, versions, sampling, corpus_digest, retries)


if __name__ == "__main__":
    main()
