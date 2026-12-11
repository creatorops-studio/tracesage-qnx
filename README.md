# TraceSage for QNX

> **Host-side analyzer for QNX 8.0 kernel traces — it finds real-time scheduling problems and explains them in plain language, with concrete fix suggestions.**
>
> Built for the [QNX Global Hackathon 2026](https://qnx.devpost.com/) — category: **Developer Tooling & Host Tools**.

## What it does

Debugging real-time scheduling on QNX is hard: a missed deadline can be caused by a priority inversion three threads away, and the kernel trace that proves it is 20,000 lines of timestamps. TraceSage reads that trace and tells you what went wrong:

- **Parses** text output from QNX `traceprinter` (from a `.kev` file captured with `tracelogger`).
- **Detects** scheduling problems: priority inversion, READY→RUNNING latency over threshold, interrupt latency, thread churn, and per-thread / per-process CPU usage.
- **Explains** each finding in plain language and **suggests a concrete fix** (e.g. raise a priority, use priority inheritance, move work out of an ISR) — via Gemini (free tier) when an API key is available, or via built-in rule-based explanations when it is not.
- **Reports** as a self-contained HTML report plus a CLI summary, with exit codes a CI job can use (`0` = clean, `1` = issues found, `2` = input error).

## Why QNX needs this

On a real-time OS a missed deadline is a system failure, not a performance dip — a medical monitor or a vehicle controller cannot "catch up later". The scheduling evidence already exists in the QNX kernel trace; TraceSage makes it readable for the engineer who has to fix the problem before the next test run.

## How it connects to QNX 8.0 (evidence for reviewers)

- **Input:** real QNX 8.0 kernel traces. Capture on the target with `tracelogger`, convert on the host with `traceprinter` (both ship with QNX SDP 8.0). The parser in `src/tracesage/parser.py` (`parse_text()` / `parse_file()`) implements the documented `traceprinter` output format: header block (`TRACE_CYCLES_PER_SEC`, `TRACE_CPU_NUM`, …) and event lines `t:<cycles> CPU:<nn> <CLASS> :<EVENT> <params>` (default format string `"t:0x%08c CPU:%02C %-16Z:%-18z"`). Format details, assumptions and the Q1/Q2 answers are in `docs/TRACE-FORMAT.md`.
- **Analysis:** the detectors in `src/tracesage/analyzer.py` (`analyze_trace()` → `analyze()`, with `_inversion_findings()`, `_ready_latency_findings()`, `_interrupt_findings()`, `_churn_findings()`, `_cpu_usage_findings()`; thresholds in the `Thresholds` dataclass) work on real QNX event classes — `THREAD` (`THCREATE`, `THREADY`, `THRUNNING`, `THSTOPPED`, `THMUTEX`, `THCONDVAR`, `THSEM`, …), `INT_ENTR`/`INT_EXIT`, `PROCESS :PROCCREATE_NAME`, `CONTROL :TIME`. The parser is `src/tracesage/parser.py`.
- **Explanation + report (built, tested 2026-12-04):** the LLM layer in `src/tracesage/llm.py` (Gemini free tier, stdlib only) and the offline rule-based explainer in `src/tracesage/explain.py` fill in each finding's explanation + fix; the self-contained HTML report is rendered by `src/tracesage/report.py`; the CLI is `src/tracesage/cli.py` (`python3 -m tracesage analyze …`). The data model they share with the analyzer is `src/tracesage/findings.py` — see `INTERFACE.md`.
- **Scope note:** TraceSage is a **host tool** (allowed by the hackathon rules as a project that "builds, tests, analyzes, or otherwise supports software targeting QNX 8.0"). No code in this repo runs on QNX itself; the QNX side is the trace it analyzes.

## Quick start

### Requirements

- **Host:** Linux, macOS, or Windows with **Python 3.12+** (no other runtime dependencies for offline mode).
- **Optional:** a Google AI Studio API key for Gemini explanations (`GEMINI_API_KEY`). Without it, TraceSage uses rule-based explanations — everything else works identically.
- **To capture a real trace** (not needed for the demo): QNX SDP 8.0 with a QEMU x86_64 target image — see [Capture a real trace](#capture-a-real-trace) below.

### Install

```bash
git clone https://github.com/creatorops-studio/tracesage-qnx.git
cd tracesage-qnx
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt   # no extra packages: stdlib only
pip install -e .                  # installs the `tracesage` command
```

### Analyze a trace

```bash
# Demo without any trace file (bundled synthetic findings — verified 2026-12-04)
python3 -m tracesage analyze --demo --output report.html
# HTML report: examples/demo-report.html is a pre-built copy of this output

# Your own trace, with AI explanations
export GEMINI_API_KEY=your-key-here
python3 -m tracesage analyze run.txt --output report.html --llm gemini

# Re-analyse saved findings (the analyzer's output format)
python3 -m tracesage analyze --findings-json examples/findings-mixed.json --output report.html

# Generate a synthetic trace to try the detectors
# (`tracesage generate` — added 2026-12-04, verified 2026-12-10)
python3 -m tracesage generate --scenario priority-inversion --output demo-inversion.txt
python3 -m tracesage analyze demo-inversion.txt --output report.html
```

Exit codes: `0` = no issues found, `1` = issues found (see the report), `2` = input error (file not found, unparsable, or captured without wide mode — see below).

## Capture a real trace

On the QNX 8.0 target (QEMU x86_64 image built with QNX SDP 8.0, toolchain `qcc -Vgcc_ntox86_64`):

```bash
# On the target — IMPORTANT: use -w (wide mode). Without it, thread events
# carry no priority, and the priority-inversion detector cannot run.
tracelogger -w -s 3 -f /tmp/run.kev

# On the host (needs a valid QNX SDP license — traceprinter checks for one)
source ~/qnx800/qnxsdp-env.sh
traceprinter -f run.kev > run.txt
python3 -m tracesage analyze run.txt --output report.html
```

- **QNX version:** QNX SDP 8.0 (QNX Everywhere, non-commercial license).
- **Target:** QEMU x86_64 (`-cpu max -m 384` per the community codelab). QEMU itself is installed and verified on the team's host: `qemu-system-x86_64` 8.2.2 (Debian 1:8.2.2+ds-0ubuntu1.20), checked 2026-12-10; no `/dev/kvm`, so TCG mode only. ⏳ Not yet verified: the exact QEMU boot command for a QNX image has not been run by this team yet, no SDP access so far; see `docs/codelab.md`).
- **Toolchain:** `qcc -Vgcc_ntox86_64` (target image build); Python 3.12 (host tool).

## Sample traces

The `examples/` folder contains synthetic traces (`.txt`, traceprinter
format) and synthetic findings (`.json`, the analyzer's output format).
The `.txt` traces exercise the parser + detectors end to end; the
`.json` files were used to test the explanation/report/CLI layers in
isolation. All of them are **synthetic — they were not captured from a
running QNX system**:

| File | Scenario | Expected result (verified 2026-12-04, end-to-end) |
|---|---|---|
| `examples/healthy.txt` | Normal scheduling, no anomalies | Exit 0, no findings |
| `examples/priority-inversion.txt` | High-priority thread stuck READY while a low-priority thread runs | Exit 1: 2 critical priority-inversion + 1 high ready-latency + 1 info CPU finding |
| `examples/deadline-miss.txt` | READY→RUNNING latency over threshold | Exit 1: ready-latency + long IRQ handler (800 µs) + CPU info |
| `examples/thread-churn.txt` | Repeated thread create/destroy | Exit 1: thread-churn finding, high severity |

The `examples/findings-*.json` files are the same scenarios as analyzer-output
JSON (used to test the explanation/report/CLI layers in isolation); all
traces and findings in `examples/` are **synthetic — not captured from a
running QNX system**.

[TODO: if a real QEMU trace is added, put it in `examples/real/` with the exact capture command and QEMU/SDP versions used, and say so here.]

## Detectors

| Detector | What it flags | Threshold / method |
|---|---|---|
| Priority inversion | High-priority thread READY for a long time while a lower-priority thread RUNNING (with `THMUTEX` nearby) | `analyzer._inversion_findings()` — inversion if a lower-priority thread runs ≥1 ms while the high-priority thread waits (`Thresholds.inversion_min_sec = 0.001`) |
| READY→RUNNING latency | Per-thread p50 / p95 / max READY→RUNNING delay | `analyzer._ready_latency_findings()` — warn at 5 ms, high at 20 ms |
| Interrupt latency | `INT_ENTR`→`INT_EXIT` duration | `analyzer._interrupt_findings()` — warn at 100 µs, high at 1 ms |
| Thread churn | Repeated create/destroy of threads | `analyzer._churn_findings()` — warn at 10 creates/s, high at 50/s |
| CPU usage | Per-thread / per-process CPU share | `analyzer._cpu_usage_findings()` — info finding above 50% of one CPU |

Priority data only exists in traces captured with `tracelogger -w` (wide mode). If a trace has no priority fields, TraceSage reports that clearly and skips the priority-inversion detector instead of guessing.

## Codelab (bonus entry)

A step-by-step tutorial, "Measure QNX 8.0 scheduling: capture a trace in QEMU, find the priority inversion, fix it, measure again": `docs/codelab.md` in this repo (the bonus entry is submitted from that file). Written during the hackathon for the Best Codelab/Tutorial bonus prize. Steps that were verified on a real QEMU boot are marked as verified; steps that were not are marked as not yet verified — the QEMU boot / SDP steps are still unverified (no SDP access yet; QEMU 8.2.2 itself is installed and verified, see above), the host-tool steps were verified 2026-12-04.

## Project status

Built 2026-12-04 – 2026-12-15 for the QNX Global Hackathon. Test status (2026-12-10, closer run): `TMPDIR=$PWD/.test-tmp PYTHONPATH=src python3 -m unittest discover -s tests -v` — **63 passed** (61 from build agents 1+2 + 2 new tests for F8 write-error handling). CLI end-to-end on the 4 sample traces, same day: healthy exit 0 (0 findings); priority-inversion exit 1 (2 critical PI + 1 high RL + 1 info); deadline-miss exit 1 (RL + 800 µs IRQ + 1 info, no PI — correct, the hog runs at higher priority); thread-churn exit 1 (1 high TC). Outputs in `qa-runs/closer-20261210/` (not part of the repo — see `.gitignore`).

Note on `/tmp`: the test suite and CLI write outputs only to paths you give them; the tests use Python's `tempfile` module, which honours `TMPDIR`. On machines where `/tmp` is a small tmpfs, run the suite with `TMPDIR` pointed at a directory under the repo (e.g. `TMPDIR=$PWD/.test-tmp`, ignored by git). A failed output write exits 2 with a clear message instead of a traceback.

## License

MIT — see [LICENSE](LICENSE).
