# INTERFACE.md — contract between build agent 1 and build agent 2

How the two build agents' code fits together. Agent 1 owns the parser +
analyzer; agent 2 owns the LLM layer, HTML report and CLI. They meet at
one data model, defined in `src/tracesage/findings.py`.

## The contract

Agent 1's analyzer exposes exactly one function:

```python
from tracesage.findings import AnalysisResult

def analyze_trace(path: str) -> AnalysisResult:
    """Parse a traceprinter text file and return findings + statistics."""
```

The CLI (`src/tracesage/cli.py`, `_analyze_trace_file`) imports it lazily
as `from .analyzer import analyze_trace`. Until agent 1 writes that module,
`tracesage analyze run.txt` exits 2 with a message saying the analyzer
is not built yet — it never pretends to work. The LLM/report/CLI layers
can be tested meanwhile with `--findings-json` / `--demo`.

## `AnalysisResult` fields (see `findings.py` for the full spec)

| Field | Meaning |
|---|---|
| `source_file` | trace file path as given on the command line |
| `trace_origin` | `"real"` / `"synthetic"` / `"unknown"` |
| `cycles_per_sec` | from the trace header (`TRACE_CYCLES_PER_SEC`) |
| `cpu_count` | from the trace header (`TRACE_CPU_NUM`) |
| `total_events` | number of event lines parsed |
| `findings` | list of `Finding`, worst severity first in the report |
| `stats` | dict, e.g. `ready_latency_us: {p50, p95, max}` |
| `warnings` | e.g. "no priority fields in this trace — captured without `-w`" |

## `Finding` fields

| Field | Meaning |
|---|---|
| `id` | stable within one report, e.g. `PI-001`, `RL-002` |
| `type` | one of `priority-inversion`, `ready-latency`, `interrupt-latency`, `thread-churn`, `cpu-usage` |
| `severity` | `critical` / `high` / `medium` / `low` / `info` |
| `title`, `summary` | one line + one sentence, shown in CLI and HTML |
| `thread` | dict with any of `pid`, `tid`, `priority`, `name` |
| `metrics` | **measured numbers only** — see below |
| `evidence` | human-readable lines citing what was actually observed |
| `explanation`, `fix`, `explanation_source` | filled in by agent 2's layers; agent 1 leaves them empty |

Conventional metric keys (the rule-based explainer reads these when
present; agent 1 may add more): `ready_wait_us`, `p50_us`, `p95_us`,
`max_us`, `threshold_us`, `duration_us`, `count`, `rate_per_s`,
`cpu_percent`, `high_priority`, `low_priority`, `high_pid`, `high_tid`,
`low_pid`, `low_tid`, `interrupt_number`, `mutex`.

## Honesty rules (from QA Q1/Q2 — binding on both agents)

1. **No invented numbers.** `metrics` holds measured values only. Anything
   inferred is labelled as such in `evidence`.
2. **No invented mutex id (QA Q2).** A `THREAD :THMUTEX` event carries only
   `pid`/`tid`. If a nearby `KER_CALL` MutexLock names the mutex, put it
   in `metrics["mutex"]` and cite it in evidence; otherwise leave `mutex`
   out and say so in evidence. The explainer phrases the fix accordingly.
3. **Missing priority (QA Q1).** If the trace has no `priority:` fields
   (captured without `tracelogger -w`), the analyzer must add a warning
   and skip the priority-inversion detector — never guess priorities.
4. **Tolerant parsing.** Skip unparsable lines, count them, report the
   count in `warnings` — never crash on a real trace's format variation.

## Testing the contract without agent 1

```bash
PYTHONPATH=src python3 -m tracesage analyze --demo --output report.html --llm off
PYTHONPATH=src python3 -m tracesage analyze --findings-json examples/findings-mixed.json --output report.html
PYTHONPATH=src python3 -m unittest discover -s tests -v   # 63 tests (2026-12-10)
```

Fixture files in `examples/` are synthetic findings JSON (not traces):
`findings-priority-inversion.json` (PI + ready-latency),
`findings-healthy.json` (no findings), `findings-mixed.json` (all 4
detector types + one info CPU finding). The synthetic *trace text*
generator (`tracesage generate`) is agent 1's work; these fixtures are
agent 2's stand-ins for its output.
