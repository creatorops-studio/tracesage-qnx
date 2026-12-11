# Trace format — what TraceSage parses and what it assumes

TraceSage reads **text output of QNX `traceprinter`** (QNX SDP 8.0),
produced from a `.kev` kernel trace captured with `tracelogger`.
It does **not** parse the binary `.kev` format.

```bash
# On the QNX target (QEMU x86_64 or hardware), capture in wide mode:
tracelogger -w -s 3 -f run.kev
# On the host (needs an SDP licence — see QA-REPORT.md Q3), convert:
traceprinter -f run.kev > run.txt
# Analyze:
python3 -m tracesage analyze run.txt --output report.html
```

## Documented format (QNX 8.0 docs)

```
TRACEPRINTER version 1.02
-- HEADER FILE INFORMATION --
TRACE_SYSNAME:: QNX
TRACE_SYS_RELEASE:: 8.0.0
TRACE_CYCLES_PER_SEC: 1000000000
TRACE_CPU_NUM: 1
...
-- KERNEL EVENTS --
t:0x4f81e320 CPU:00 THREAD :THRUNNING pid:1 tid:1
```

Default event format string: `"t:0x%08c CPU:%02C %-16Z:%-18z"`.

Event classes used by the detectors:

| Class | Events used | Notes |
|---|---|---|
| `THREAD` | `THCREATE`, `THREADY`, `THRUNNING`, `THSTOPPED`, `THMUTEX`, `THSEM`, `THCONDVAR`, `THSEND`, `THRECEIVE`, `THREPLY`, `THNANOSLEEP`, `THSIGSUSPEND`, `THSIGWAITINFO`, `THJOIN`, `THINTR`, `THWAITPAGE`, `THNET_SEND`, `THNET_REPLY`, `THDESTROY`, `THDEAD` | `priority:`/`policy:` only in wide mode |
| `PROCESS` | `PROCCREATE_NAME` (`ppid`/`pid`/`name`) | Gives threads human-readable process names |
| `INT_ENTR` / `INT_EXIT` | interrupt number as the event field (`INT_ENTR :7`) | `int:`/`irq:` parameters accepted too |
| `CONTROL` | `TIME`, ... | Ignored by the detectors |
| `KER_CALL` / `KER_EXIT` | — | Ignored (see Q2 below) |

## What the parser assumes — and what it does not

1. **Version is never hard-coded.** The `TRACEPRINTER version` line is
   recorded and ignored. (QA Q4: the 2009 docs show version 1.02; SDP
   releases change it.)
2. **Parameters are generic.** Every event parameter is parsed as a
   `key:value` token. Parameter counts vary between fast/wide mode; the
   parser does not expect a fixed set per event.
3. **Continuation lines.** If a line consists only of `key:value`
   tokens (e.g. a `PROCCREATE_NAME` split over two lines), it is merged
   into the previous event's parameters.
4. **Tolerant, never crashing.** Lines that cannot be understood are
   skipped and counted (`AnalysisResult.warnings` gets a summary line;
   `stats["parser_skipped_lines"]` holds the count). A file with no
   events, or with no `TRACE_CYCLES_PER_SEC`, is an input error:
   `analyze_trace()` raises `ValueError` (CLI exit code 2).
5. **Timestamps are cycles.** `t:0x...` is a cycle count; seconds come
   from `TRACE_CYCLES_PER_SEC`. Events are processed in cycle order
   (sorted, stable) regardless of file order.
6. **One CPU per event.** Inversion accounting is per CPU, using the
   `CPU:` field of each event: a high-priority thread is only counted
   as blocked by a lower-priority thread running **on the same CPU**.

## Q1 — traces captured without `-w` (no priority data)

Only wide mode (`tracelogger -w`) writes `priority:`/`policy:` on
THREAD events. A file without them still parses and the ready-latency,
interrupt-latency and thread-churn detectors still run — but the
priority-inversion detector cannot run, because it needs priorities.
In that case the analyzer adds a warning:

> `no priority fields in trace: capture with `tracelogger -w` to enable
> priority-inversion detection`

and emits no inversion findings. It never guesses priorities.

## Q2 — where does mutex information come from?

It does not — not from the trace. `THREAD :THMUTEX` carries only
`pid`/`tid`; the traceprinter format has **no mutex id** on THREAD
events. So a priority-inversion finding:

- records `blocked_on_mutex` in its evidence (true when the victim's
  last blocking event before the wait was `THMUTEX`);
- omits `metrics["mutex"]` entirely and states in the evidence that
  the blocking mutex is not identified by the trace;
- establishes the inversion from the timing pattern itself: a
  high-priority thread READY while a lower-priority thread RUNNING on
  the same CPU.

`KER_CALL` MutexLock events are **not** used for mutex identity: their
traceprinter rendering is not verified against the QNX 8.0 docs used
here, and a raw mutex address is not an identity anyway. If a future
version verifies that rendering, `metrics["mutex"]` can be filled
then, with the source cited in the evidence.

## Detectors and default thresholds

All thresholds are tunable via `tracesage.analyzer.Thresholds`.

| Detector | Rule | Default threshold | Severity |
|---|---|---|---|
| priority-inversion | high-prio thread READY while lower-prio thread RUNNING on same CPU, accumulated lower-prio run time ≥ threshold | 1 ms | `critical` (an inversion is a correctness failure on a hard real-time system, not a performance nit; magnitude is in `metrics["ready_wait_us"]`) |
| ready-latency | per-thread READY→RUNNING p50/p95/max; one finding per thread whose worst wait ≥ threshold | warn 5 ms, high at p95 ≥ 20 ms | `medium` / `high` |
| interrupt-latency | worst `INT_ENTR`→`INT_EXIT` per interrupt ≥ threshold | warn 100 us, high 1 ms | `medium` / `high` |
| thread-churn | thread creates/second ≥ threshold, or ≥ 5 threads living < 1 ms | warn 10/s, high 50/s | `medium` / `high` |
| cpu-usage (info) | a thread used > 50% of one CPU's wall-clock time | 50% | `info` (never affects the exit code) |

A note on inversion vs. latency: the two detectors are deliberately
separated by *cause*. If the waiter is delayed while a **lower**-priority
thread runs, that is an inversion. If it is delayed while a
**higher**-priority thread (or an interrupt) runs, that is a latency
finding, not an inversion. The synthetic `deadline-miss` trace
demonstrates the second case (a prio-60 thread overruns while a
prio-50 thread waits); the `priority-inversion` trace demonstrates
the first.

## Synthetic traces (for tests and demo)

`tracesage.generator.generate(scenario)` produces deterministic
traceprinter-format text; files live in `examples/*.txt`. They are
marked in the header (`TRACE_SYNTHETIC_SCENARIO: ...`) and
`analyze_trace()` reports `trace_origin: "synthetic"` for them.
They are test fixtures, not real QNX measurements — anything that
ships them must say so.

| Scenario | Expected findings |
|---|---|
| `healthy` | none (exit 0) |
| `priority-inversion` | PI-001, PI-002 (`critical`), RL-001, CU-001 (`info`) |
| `deadline-miss` | RL-001, IL-001, CU-001 (`info`) — no inversion |
| `thread-churn` | TC-001, CU-001 (`info`) |
