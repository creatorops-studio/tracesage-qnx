"""Command-line interface for TraceSage for QNX.

Usage (from the repo root, with ``src`` on the path — see README)::

    python3 -m tracesage analyze run.txt --output report.html
    python3 -m tracesage analyze run.txt --output report.html --llm gemini
    python3 -m tracesage analyze --findings-json findings.json --output report.html
    python3 -m tracesage analyze --demo --output report.html
    python3 -m tracesage explain --findings-json findings.json
    python3 -m tracesage generate --scenario priority-inversion --output demo.txt

Exit codes (per DECISION.md): 0 = no issues found, 1 = issues found,
2 = input error (file not found, unparsable input, or a trace the
analyzer cannot use).

Two input paths exist on purpose:

* a trace text file — needs the parser + analyzer from build agent 1
  (``tracesage.analyzer.analyze_trace``). If that module is not there
  yet, the CLI says so plainly (exit 2) instead of pretending to work.
* a findings JSON file (``--findings-json``) — the analyzer's output
  format (see ``tracesage.findings``). This is how the LLM / report /
  CLI layers are tested and demoed before the analyzer exists, and how
  a saved analysis can be re-explained or re-rendered later.

``--demo`` is a shortcut for the bundled synthetic priority-inversion
findings fixture; it exists so the tool can be demonstrated and QA-tested
with no QNX trace at all.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .explain import explain_all
from .findings import AnalysisResult
from .llm import explain_with_llm, get_api_key
from .report import render_html, write_html

# Scenario names for `tracesage generate` — the generator module is
# build agent 1's; import lazily with a literal fallback so the CLI
# still works for --demo / --findings-json if it is ever missing.
try:
    from .generator import SCENARIOS as _GENERATOR_SCENARIOS
except ImportError:
    _GENERATOR_SCENARIOS = (
        "healthy", "priority-inversion", "deadline-miss", "thread-churn")

# Location of the bundled demo fixture, relative to this file.
_DEMO_FIXTURE = Path(__file__).resolve().parent.parent.parent / "examples" / "findings-priority-inversion.json"


def _load_findings_json(path: str) -> AnalysisResult:
    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(f"cannot read findings file {path!r}: {exc}") from exc
    try:
        return AnalysisResult.from_json(text)
    except (ValueError, json.JSONDecodeError) as exc:
        raise ValueError(f"invalid findings JSON in {path!r}: {exc}") from exc


def _analyze_trace_file(path: str) -> AnalysisResult:
    """Run agent 1's parser + analyzer on a traceprinter text file."""
    if not Path(path).is_file():
        raise ValueError(f"trace file not found: {path}")
    try:
        from .analyzer import analyze_trace  # agent 1 — parser + detectors
    except ImportError as exc:
        raise ValueError(
            "the trace parser/analyzer (tracesage.analyzer) is not built yet — "
            "build agent 1 owns it. Until then, analyze a findings JSON file "
            "with --findings-json, or try the bundled demo with --demo."
        ) from exc
    return analyze_trace(path)


def _explain(result: AnalysisResult, llm_mode: str, api_key: str | None):
    """Apply explanations; returns (result, mode_used, warnings)."""
    if llm_mode == "off":
        explain_all(result)
        return result, "rule-based", []
    if llm_mode == "gemini":
        if not get_api_key(api_key):
            raise ValueError(
                "--llm gemini needs an API key: set GEMINI_API_KEY or pass "
                "--api-key. Use --llm auto (default) to fall back to "
                "rule-based explanations when no key is available."
            )
        return explain_with_llm(result, api_key)
    # "auto": Gemini when a key exists, rule-based otherwise (never fails).
    return explain_with_llm(result, api_key)


def _print_summary(result: AnalysisResult, llm_mode: str) -> None:
    counts = result.severity_counts()
    print(f"TraceSage {__version__} — {result.source_file or 'trace'}")
    print(f"Events: {result.total_events:,}  CPUs: {result.cpu_count}  "
          f"Explanations: {llm_mode}")
    print("Findings: " + ", ".join(
        f"{counts[name]} {name}" for name in
        ("critical", "high", "medium", "low", "info") if counts[name]
    ) or "Findings: none")
    for warning in result.warnings:
        print(f"Warning: {warning}")
    for finding in result.sorted_findings():
        print(f"  [{finding.severity.upper():8}] {finding.id}: {finding.title}")


def _exit_code(result: AnalysisResult) -> int:
    """0 = clean (no findings, or info-only observations), 1 = real problems."""
    if not result.findings or result.worst_severity() == "info":
        return 0
    return 1


def cmd_analyze(args: argparse.Namespace) -> int:
    try:
        if args.demo:
            result = _load_findings_json(str(_DEMO_FIXTURE))
            result.source_file = "demo: synthetic priority-inversion findings"
        elif args.findings_json:
            result = _load_findings_json(args.findings_json)
        elif args.trace:
            result = _analyze_trace_file(args.trace)
        else:
            raise ValueError(
                "give a trace file, --findings-json FILE, or --demo"
            )
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2

    try:
        result, mode, warnings = _explain(result, args.llm, args.api_key)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    result.warnings.extend(warnings)

    _print_summary(result, mode)
    if args.json_out:
        # F8 (QA round 1): a failed write (e.g. /tmp full, missing dir)
        # must exit 2 with a clear message, not crash with a traceback
        # (and never exit 1, which means "issues found").
        try:
            Path(args.json_out).write_text(result.to_json(), encoding="utf-8")
        except OSError as exc:
            print(f"Error: cannot write findings JSON to {args.json_out!r}: {exc}",
                  file=sys.stderr)
            return 2
        print(f"Findings JSON: {args.json_out}")
    if args.output:
        try:
            write_html(result, args.output, llm_mode=mode)
        except OSError as exc:
            print(f"Error: cannot write HTML report to {args.output!r}: {exc}",
                  file=sys.stderr)
            return 2
        print(f"HTML report: {args.output}")
    else:
        # No --output: still show the explanations on stdout.
        for finding in result.sorted_findings():
            print(f"\n[{finding.id}] {finding.title}")
            print(f"  {finding.explanation}")
            for step in finding.fix:
                print(f"  - {step}")
    return _exit_code(result)


def cmd_explain(args: argparse.Namespace) -> int:
    """Print explanations for a findings file (tests the LLM layer alone)."""
    try:
        result = _load_findings_json(args.findings_json)
        result, mode, warnings = _explain(result, args.llm, args.api_key)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    result.warnings.extend(warnings)
    print(f"Explanations: {mode}")
    for warning in result.warnings:
        print(f"Warning: {warning}")
    for finding in result.sorted_findings():
        print(f"\n[{finding.id}] {finding.title} ({finding.explanation_source})")
        print(f"  {finding.explanation}")
        for step in finding.fix:
            print(f"  - {step}")
    return 0


def cmd_generate(args: argparse.Namespace) -> int:
    """Write a synthetic trace (build agent 1's generator).

    The trace is synthetic test data, not a real QNX measurement —
    ``generate()`` marks it in the header (``TRACE_SYNTHETIC_SCENARIO``).
    """
    try:
        from .generator import generate
    except ImportError as exc:
        print("Error: the synthetic trace generator (tracesage.generator) "
              f"is not built yet: {exc}", file=sys.stderr)
        return 2
    try:
        text = generate(args.scenario)
    except ValueError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 2
    if args.output:
        # F8: same rule as analyze — a failed write exits 2, no traceback.
        try:
            Path(args.output).write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"Error: cannot write synthetic trace to {args.output!r}: {exc}",
                  file=sys.stderr)
            return 2
        print(f"Synthetic trace ({args.scenario}): {args.output}")
    else:
        sys.stdout.write(text)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="tracesage",
        description="TraceSage for QNX — explain QNX 8.0 kernel traces in plain language.",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    analyze = sub.add_parser(
        "analyze", help="analyze a trace (or findings JSON) and write a report")
    analyze.add_argument("trace", nargs="?", help="traceprinter text file to analyze")
    analyze.add_argument("--findings-json", help="findings JSON file (analyzer output) instead of a trace")
    analyze.add_argument("--demo", action="store_true",
                         help="analyze the bundled synthetic priority-inversion findings")
    analyze.add_argument("--output", "-o", help="HTML report path (default: print explanations to stdout)")
    analyze.add_argument("--json-out", help="also write findings (with explanations) as JSON")
    analyze.add_argument("--llm", choices=["auto", "gemini", "off"], default="auto",
                         help="explanations: auto = Gemini if GEMINI_API_KEY is set, else rule-based (default); gemini = require Gemini; off = rule-based only")
    analyze.add_argument("--api-key", help="Gemini API key (prefer GEMINI_API_KEY env var)")
    analyze.set_defaults(func=cmd_analyze)

    explain = sub.add_parser(
        "explain", help="print explanations for a findings JSON file")
    explain.add_argument("--findings-json", required=True, help="findings JSON file")
    explain.add_argument("--llm", choices=["auto", "gemini", "off"], default="auto")
    explain.add_argument("--api-key", help="Gemini API key (prefer GEMINI_API_KEY env var)")
    explain.set_defaults(func=cmd_explain)

    generate = sub.add_parser(
        "generate", help="write a synthetic traceprinter-format trace")
    generate.add_argument(
        "--scenario", choices=list(_GENERATOR_SCENARIOS),
        default="priority-inversion",
        help="which synthetic trace to generate (default: priority-inversion)")
    generate.add_argument(
        "--output", "-o",
        help="output file (default: print the trace to stdout)")
    generate.set_defaults(func=cmd_generate)
    return parser


def main(argv: list | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
