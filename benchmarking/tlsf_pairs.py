"""SyFCo pairs with an explicit, already-Mealy native fallback."""
from __future__ import annotations

import os
import subprocess

from benchlib import read_part


def converter_commands(root):
    build_tests = root / "build/tests"
    return {
        "SYFCO": os.environ.get("SYFCO", "syfco"),
        "TLSF_FRONTEND_INSPECT": os.environ.get("TLSF_FRONTEND_INSPECT", build_tests / "tlsf-frontend-inspect"),
        "LTL_FORMULA_CANONICALIZE": os.environ.get("LTL_FORMULA_CANONICALIZE", build_tests / "ltl-formula-canonicalize"),
    }


def native_inspect(executable, source, timeout, *, run_command=None):
    run_command = run_command or subprocess.run
    result = run_command([str(executable), str(source)], check=True, capture_output=True,
                         timeout=timeout)
    fields = result.stdout.split(b"\0")
    if len(fields) != 7 or fields[-1]:
        raise RuntimeError(f"malformed native inspector output for {source.name}")
    return tuple(field.decode("utf-8") for field in fields[:-1])


def convert_pair(syfco, source, part, timeout, target=None, canonicalizer=None,
                 fallback_inspect=None, *, rewrite_strict=True, quote_aps=False,
                 require_format_rejection=False, run_command=None):
    """Return (formula, converter, SyFCo error).

    With rewrite_strict=False, use pre-Strict SyFCo conversion and query source
    semantics after conversion only when adapting to a target.
    With require_format_rejection=True, the fallback requires SyFCo's status 1
    and a format conversion diagnostic.
    With quote_aps=True, SyFCo quotes formula atoms and keeps partition spelling.
    The optional run_command callable follows the subprocess.run contract.
    """
    run_command = run_command or subprocess.run

    def run(cmd, **kwargs):
        return run_command(cmd, check=True, capture_output=True, text=True,
                           timeout=timeout, **kwargs).stdout

    def inspect_semantics():
        result = run_command([syfco, "--print-semantics", str(source)],
                             capture_output=True, text=True, timeout=timeout)
        tokens = {token.strip() for token in result.stdout.strip().split(",")}
        models = tokens & {"Mealy", "Moore"}
        valid = tokens <= {"Mealy", "Moore", "Strict"} and len(models) == 1
        return result, next(iter(models)) if valid else None, "Strict" in tokens

    semantics, model, strict = inspect_semantics() if rewrite_strict else (None, None, False)
    if require_format_rejection and semantics is not None:
        semantics.check_returncode()
    # Preserve the source timing model here; target adaptation follows below.
    # Pull next outwards to avoid SyFCo's unsupported strong-next printing.
    strict_flags = (["--overwrite-semantics", model, "-pxo"]
                    if model and strict else [])
    quote_flags = ["--quote", "double"] if quote_aps else []
    try:
        formula = run([syfco, "--format", "ltlxba", "--mode", "fully",
                       *strict_flags, *quote_flags, "--part-file", str(part), str(source)])
    except subprocess.CalledProcessError as error:
        if fallback_inspect is None or target != "Mealy":
            raise
        if require_format_rejection and (
            error.returncode != 1
            or not (error.stderr or "").startswith('"Conversion Error":')
        ):
            raise
        formula, inputs, outputs, _, _, _ = native_inspect(
            fallback_inspect, source, timeout, run_command=run_command,
        )
        part.write_text(".inputs" + (" " + inputs.replace(",", " ") if inputs else "") +
                        "\n.outputs" + (" " + outputs.replace(",", " ") if outputs else "") + "\n")
        reason = (error.stderr or error.stdout or str(error)).strip()
        return formula.rstrip() + "\n", "tlsf-tools", reason
    # Only formula-conversion rejection permits the native fallback. A metadata
    # failure after successful conversion must still be reported as an error.
    if semantics is None and target:
        semantics, model, _ = inspect_semantics()
    if semantics is not None:
        semantics.check_returncode()
        if model is None:
            raise ValueError(f"unsupported source semantics: {semantics.stdout.strip()}")
    # SyFCo's overwrite-target changes metadata. Adapt the infinite-LTL AST.
    if target and model != target:
        if canonicalizer is None:
            raise ValueError("target adaptation requires --canonicalizer")
        inputs, outputs = read_part(part, strict=True)
        formula = run([str(canonicalizer), "--delay-aps",
                       inputs if model == "Moore" else outputs], input=formula)
    return formula.rstrip() + "\n", "syfco", ""
