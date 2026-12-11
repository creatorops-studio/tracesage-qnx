"""TraceSage for QNX — scheduling analysis of parsed kernel traces.

Four detectors run over :class:`~tracesage.parser.TraceData`:

1. **priority-inversion** — a high-priority thread waits READY (or
   blocked on a mutex) while a lower-priority thread runs on the same
   CPU. Needs ``priority:`` on THREAD events, i.e. a trace captured
   with ``tracelogger -w`` (see QA note Q1 in ``QA-REPORT.md``).
2. **ready-latency** — per-thread READY → RUNNING delay statistics
   (p50/p95/max); one finding per thread whose worst wait exceeds the
   budget.
3. **interrupt-latency** — ``INT_ENTR`` → ``INT_EXIT`` duration per
   interrupt number; one finding per interrupt whose worst handler
   exceeds the budget.
4. **thread-churn** — threads created/destroyed at a high rate, or
   many very short-lived threads.

Plus informational ``cpu-usage`` findings for any thread using more
than half of one CPU's wall-clock time, and supporting statistics.

This module implements the contract in :mod:`tracesage.findings`:
:func:`analyze` returns an :class:`~tracesage.findings.AnalysisResult`
built from :class:`~tracesage.findings.Finding` objects, with metrics
in microseconds and the conventional keys the explanation layer reads
(``ready_wait_us``, ``p50_us``, ``p95_us``, ``max_us``,
``threshold_us``, ``duration_us``, ``count``, ``rate_per_s``,
``cpu_percent``, ``high_priority``, ``low_priority``, ``high_pid``,
``high_tid``, ``low_pid``, ``low_tid``, ``interrupt_number``).

Answer to QA note Q2 (where does mutex information come from?):
``THREAD :THMUTEX`` carries only ``pid``/``tid`` — the traceprinter
format has no mutex id on THREAD events, so this module does **not**
claim to know which mutex is involved. An inversion finding records
``blocked_on_mutex`` in its evidence (True when the victim's last
blocking event before the wait was ``THMUTEX``) and omits ``mutex``
from metrics, stating in the evidence that the mutex is not
identified by the trace. The inversion is established from the
timing pattern itself: high-priority thread READY + lower-priority
thread RUNNING on the same CPU. ``KER_CALL`` MutexLock events are
not used for mutex identity: their traceprinter rendering is not
verified against the QNX 8.0 docs used here, and a raw mutex address
is not an identity anyway.

Severity policy: a priority inversion is a correctness failure on a
hard real-time system, not a performance nit, so every inversion
finding is ``critical``; the magnitude is carried in
``metrics["ready_wait_us"]`` and the score. Other detectors use
``high``/``medium`` against their thresholds.
"""

from __future__ import annotations

from dataclasses import dataclass

from .findings import AnalysisResult, Finding
from .parser import BLOCKING_THREAD_EVENTS, TraceData, parse_file

__all__ = [
    "Thresholds",
    "analyze",
    "analyze_trace",
]

# Default thresholds. All are tunable through Thresholds; the defaults
# are documented in docs/TRACE-FORMAT.md.
DEFAULT_INVERSION_MIN_SEC = 0.001  # 1 ms of lower-prio running while waiting
DEFAULT_READY_WARN_SEC = 0.005  # 5 ms READY->RUNNING (cf. codelab ">5ms")
DEFAULT_READY_HIGH_SEC = 0.020  # 20 ms
DEFAULT_IRQ_WARN_SEC = 0.0001  # 100 us inside an interrupt handler
DEFAULT_IRQ_HIGH_SEC = 0.001  # 1 ms
DEFAULT_CHURN_WARN_PER_SEC = 10.0
DEFAULT_CHURN_HIGH_PER_SEC = 50.0
DEFAULT_SHORT_LIVED_SEC = 0.001  # 1 ms lifetime counts as short-lived
DEFAULT_CPU_SHARE_INFO = 0.5  # >50% of one CPU's wall time -> info finding

_ID_PREFIX = {
    "priority-inversion": "PI",
    "ready-latency": "RL",
    "interrupt-latency": "IL",
    "thread-churn": "TC",
    "cpu-usage": "CU",
}


@dataclass
class Thresholds:
    """Tunable cut-offs for the detectors (all in seconds unless noted)."""

    inversion_min_sec: float = DEFAULT_INVERSION_MIN_SEC
    ready_warn_sec: float = DEFAULT_READY_WARN_SEC
    ready_high_sec: float = DEFAULT_READY_HIGH_SEC
    irq_warn_sec: float = DEFAULT_IRQ_WARN_SEC
    irq_high_sec: float = DEFAULT_IRQ_HIGH_SEC
    churn_warn_per_sec: float = DEFAULT_CHURN_WARN_PER_SEC
    churn_high_per_sec: float = DEFAULT_CHURN_HIGH_PER_SEC
    short_lived_sec: float = DEFAULT_SHORT_LIVED_SEC
    cpu_share_info: float = DEFAULT_CPU_SHARE_INFO


def _us(seconds: float) -> int:
    """Seconds -> whole microseconds (metrics use us, per the contract)."""
    return int(round(seconds * 1_000_000))


def _fmt_us(microseconds: float) -> str:
    if microseconds >= 10_000:
        return f"{microseconds / 1000:,.1f} ms"
    return f"{int(round(microseconds)):,} us"


def _percentile(values: list, pct: float) -> float:
    """Linear-interpolation percentile (no statistics-module surprises)."""
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (pct / 100) * (len(ordered) - 1)
    low = int(rank)
    frac = rank - low
    if low + 1 >= len(ordered):
        return float(ordered[-1])
    return ordered[low] * (1 - frac) + ordered[low + 1] * frac


class _ThreadState:
    __slots__ = (
        "pid", "tid", "prio", "policy", "state", "ready_since",
        "ready_cycles", "ready_prio", "ready_cpu", "inversion_accum",
        "blockers", "last_block", "run_start", "cpu_time",
        "cpu_time_by_cpu", "create_time", "name",
    )

    def __init__(self, pid: int, tid: int) -> None:
        self.pid = pid
        self.tid = tid
        self.prio: int | None = None
        self.policy: int | None = None
        self.state: str = "unknown"  # unknown|ready|running|blocked|dead
        self.ready_since: float | None = None
        self.ready_cycles: int | None = None
        self.ready_prio: int | None = None
        self.ready_cpu: int | None = None
        self.inversion_accum: float = 0.0
        self.blockers: dict = {}  # thread key -> seconds run during the wait
        self.last_block: str | None = None
        self.run_start: float | None = None
        self.cpu_time: float = 0.0
        self.cpu_time_by_cpu: dict = {}
        self.create_time: float | None = None
        self.name: str | None = None

    @property
    def key(self) -> tuple:
        return (self.pid, self.tid)


class _IdAllocator:
    """Stable finding ids per type: PI-001, RL-001, ..."""

    def __init__(self) -> None:
        self._counters: dict = {}

    def next(self, finding_type: str) -> str:
        prefix = _ID_PREFIX[finding_type]
        number = self._counters.get(prefix, 0) + 1
        self._counters[prefix] = number
        return f"{prefix}-{number:03d}"


def analyze_trace(path: str, thresholds: Thresholds | None = None) -> AnalysisResult:
    """Parse a traceprinter text file and analyze it.

    This is the entry point the CLI uses
    (``tracesage.cli._analyze_trace_file``). Raises ValueError with a
    message starting ``"analyzer: ..."`` when the file cannot be
    analyzed (unreadable, no events, no cycles-per-second base) so the
    CLI can report exit code 2.
    """
    try:
        trace = parse_file(path)
    except ValueError as exc:  # parse_file raises ParseError (a ValueError)
        raise ValueError(f"analyzer: {exc}") from exc
    result = analyze(trace, thresholds)
    result.source_file = path
    return result


def analyze(trace: TraceData, thresholds: Thresholds | None = None,
            source_file: str = "", trace_origin: str = "unknown") -> AnalysisResult:
    """Run all detectors over a parsed trace.

    Raises ValueError when the trace cannot be analyzed at all (no
    events, or no ``TRACE_CYCLES_PER_SEC`` time base). A trace without
    priority data still analyzes: the inversion detector is skipped
    and a warning is recorded instead.
    """
    th = thresholds or Thresholds()
    if not trace.events:
        raise ValueError(
            "analyzer: no kernel events found in input — check that the "
            "file is traceprinter text output (from "
            "`traceprinter -f run.kev`), not the raw .kev binary")
    if trace.cycles_per_sec is None:
        raise ValueError(
            "analyzer: header has no TRACE_CYCLES_PER_SEC, so cycle counts "
            "cannot be converted to seconds and no time-based detector "
            "can run")

    if trace_origin == "unknown" and "TRACE_SYNTHETIC_SCENARIO" in trace.header:
        trace_origin = "synthetic"

    events = sorted(trace.events, key=lambda ev: ev.cycles)
    first_sec = events[0].time_sec
    last_sec = events[-1].time_sec
    assert first_sec is not None and last_sec is not None
    duration = last_sec - first_sec

    ids = _IdAllocator()
    warnings = list(trace.warnings)
    if trace.skipped_lines:
        warnings.append(
            f"{trace.skipped_lines} line(s) could not be parsed and were "
            "skipped; see parser warnings for the first ones")
    if not trace.has_priority:
        warnings.append(
            "no priority fields in trace: capture with `tracelogger -w` "
            "to enable priority-inversion detection")

    threads: dict = {}
    process_names: dict = {}
    running_on_cpu: dict = {}  # cpu -> thread key
    ready_on_cpu: dict = {}  # cpu -> set of thread keys
    waits: list = []  # completed READY -> RUNNING waits
    ready_latencies: dict = {}  # thread key -> [wait seconds]
    irq_open: dict = {}  # (cpu, irq) -> (start sec, start cycles)
    irq_worst: dict = {}  # irq -> (duration sec, start cycles, end cycles)
    irq_durations: dict = {}  # irq -> [seconds]
    irq_unmatched_exits = 0
    creates_per_pid: dict = {}
    destroys_per_pid: dict = {}
    lifetimes_per_pid: dict = {}  # pid -> [lifetime seconds]
    short_lived_per_pid: dict = {}
    last_time: float | None = None

    def get_thread(pid: int, tid: int) -> _ThreadState:
        key = (pid, tid)
        thread = threads.get(key)
        if thread is None:
            thread = _ThreadState(pid, tid)
            threads[key] = thread
        return thread

    def stop_running(key: tuple, now: float) -> None:
        thread = threads.get(key)
        cpu = next(
            (c for c, k in running_on_cpu.items() if k == key), None)
        if thread is not None and thread.run_start is not None:
            run = now - thread.run_start
            thread.cpu_time += run
            if cpu is not None:
                thread.cpu_time_by_cpu[cpu] = (
                    thread.cpu_time_by_cpu.get(cpu, 0.0) + run)
            thread.run_start = None
        if cpu is not None:
            del running_on_cpu[cpu]

    for ev in events:
        now = ev.time_sec
        assert now is not None

        # Advance time: credit inversion accumulation for the elapsed
        # interval, during which the per-CPU running thread is unchanged.
        if last_time is not None and now > last_time:
            dt = now - last_time
            for cpu, running_key in running_on_cpu.items():
                running = threads.get(running_key)
                if running is None or running.prio is None:
                    continue
                for ready_key in ready_on_cpu.get(cpu, ()):
                    ready = threads.get(ready_key)
                    if (ready is not None and ready.ready_prio is not None
                            and ready.ready_prio > running.prio):
                        ready.inversion_accum += dt
                        ready.blockers[running_key] = (
                            ready.blockers.get(running_key, 0.0) + dt)
        last_time = now

        if ev.cls == "PROCESS" and ev.event == "PROCCREATE_NAME":
            pid = ev.pid
            if pid is not None:
                process_names[pid] = ev.params.get("name", f"pid {pid}")
            continue

        if ev.cls in ("INT_ENTR", "INT_EXIT"):
            irq = _irq_id(ev)
            if ev.cls == "INT_ENTR":
                irq_open[(ev.cpu, irq)] = (now, ev.cycles)
            else:
                opened = irq_open.pop((ev.cpu, irq), None)
                if opened is None:
                    irq_unmatched_exits += 1
                else:
                    start_sec, start_cycles = opened
                    length = now - start_sec
                    irq_durations.setdefault(irq, []).append(length)
                    worst = irq_worst.get(irq)
                    if worst is None or length > worst[0]:
                        irq_worst[irq] = (length, start_cycles, ev.cycles)
            continue

        if ev.cls != "THREAD":
            continue
        key = ev.thread_key
        if key is None:
            continue
        thread = get_thread(*key)
        if ev.priority is not None:
            thread.prio = ev.priority
        if ev.get_int("policy") is not None:
            thread.policy = ev.get_int("policy")

        if ev.event == "THCREATE":
            creates_per_pid[thread.pid] = creates_per_pid.get(thread.pid, 0) + 1
            thread.create_time = now
            thread.state = "blocked"
            continue

        if ev.event == "THREADY":
            thread.state = "ready"
            thread.ready_since = now
            thread.ready_cycles = ev.cycles
            thread.ready_prio = thread.prio
            thread.ready_cpu = ev.cpu
            thread.inversion_accum = 0.0
            thread.blockers = {}
            ready_on_cpu.setdefault(ev.cpu, set()).add(key)
            continue

        if ev.event == "THRUNNING":
            if thread.ready_since is not None:
                wait = now - thread.ready_since
                waits.append({
                    "thread": thread, "wait": wait,
                    "inversion": thread.inversion_accum,
                    "blockers": dict(thread.blockers),
                    "ready_cycles": thread.ready_cycles,
                    "run_cycles": ev.cycles,
                    "blocked_on_mutex": thread.last_block == "THMUTEX",
                    "cpu": thread.ready_cpu,
                })
                ready_latencies.setdefault(key, []).append(wait)
            for cpu_set in ready_on_cpu.values():
                cpu_set.discard(key)
            thread.state = "running"
            thread.run_start = now
            thread.ready_since = None
            running_on_cpu[ev.cpu] = key
            continue

        if ev.event in BLOCKING_THREAD_EVENTS:
            stop_running(key, now)
            thread.last_block = ev.event
            if ev.event in ("THDESTROY", "THDEAD"):
                # Dead threads never run again: drop any open wait.
                for cpu_set in ready_on_cpu.values():
                    cpu_set.discard(key)
                thread.ready_since = None
                thread.state = "dead"
                destroys_per_pid[thread.pid] = destroys_per_pid.get(thread.pid, 0) + 1
                if thread.create_time is not None:
                    lifetime = now - thread.create_time
                    lifetimes_per_pid.setdefault(thread.pid, []).append(lifetime)
                    if lifetime < th.short_lived_sec:
                        short_lived_per_pid[thread.pid] = (
                            short_lived_per_pid.get(thread.pid, 0) + 1)
            else:
                # A thread that blocks (e.g. THMUTEX) while it has an open
                # READY -> RUNNING wait is still waiting: keep ready_since
                # and the ready-set entry so the wait keeps accumulating
                # inversion time until the thread actually runs.
                thread.state = "blocked"
            continue
        # Any other THREAD event is ignored, not an error.

    # Close open intervals at the end of the trace.
    if last_time is not None:
        for key, thread in threads.items():
            if thread.run_start is not None:
                run = last_time - thread.run_start
                thread.cpu_time += run
                cpu = next(
                    (c for c, k in running_on_cpu.items() if k == key), None)
                if cpu is not None:
                    thread.cpu_time_by_cpu[cpu] = (
                        thread.cpu_time_by_cpu.get(cpu, 0.0) + run)
                thread.run_start = None
            if thread.ready_since is not None:
                wait = last_time - thread.ready_since
                waits.append({
                    "thread": thread, "wait": wait,
                    "inversion": thread.inversion_accum,
                    "blockers": dict(thread.blockers),
                    "ready_cycles": thread.ready_cycles,
                    "run_cycles": events[-1].cycles,
                    "blocked_on_mutex": thread.last_block == "THMUTEX",
                    "cpu": thread.ready_cpu,
                })
                ready_latencies.setdefault(key, []).append(wait)

    findings: list = []
    findings.extend(_inversion_findings(waits, th, ids, process_names, threads))
    findings.extend(_ready_latency_findings(ready_latencies, th, ids, threads,
                                            process_names))
    findings.extend(_interrupt_findings(irq_worst, irq_durations, th, ids))
    findings.extend(_churn_findings(
        duration, creates_per_pid, destroys_per_pid, lifetimes_per_pid,
        short_lived_per_pid, th, ids))
    findings.extend(_cpu_usage_findings(threads, duration, th, ids,
                                        process_names))

    stats = _build_stats(
        trace, threads, process_names, ready_latencies, irq_durations,
        creates_per_pid, destroys_per_pid, irq_unmatched_exits, duration)

    return AnalysisResult(
        source_file=source_file,
        trace_origin=trace_origin,
        cycles_per_sec=trace.cycles_per_sec or 0,
        cpu_count=trace.cpu_count or 0,
        total_events=len(trace.events),
        findings=findings,
        stats=stats,
        warnings=warnings,
    )


def _thread_dict(thread: _ThreadState, process_names: dict) -> dict:
    info: dict = {"pid": thread.pid, "tid": thread.tid}
    if thread.prio is not None:
        info["priority"] = thread.prio
    name = process_names.get(thread.pid)
    if name:
        info["name"] = name
    return info


def _label(thread: _ThreadState, process_names: dict) -> str:
    name = process_names.get(thread.pid)
    base = f"pid {thread.pid}, tid {thread.tid}"
    if thread.prio is not None:
        base += f", priority {thread.prio}"
    return f"{name} ({base})" if name else base


def _inversion_findings(waits: list, th: Thresholds, ids: _IdAllocator,
                        process_names: dict, threads: dict) -> list:
    findings = []
    for wait in waits:
        victim = wait["thread"]
        if (victim.ready_prio is None
                or wait["inversion"] < th.inversion_min_sec
                or wait["wait"] < th.inversion_min_sec
                or not wait["blockers"]):
            continue
        wait_us = _us(wait["wait"])
        inv_us = _us(wait["inversion"])
        # Dominant blocker: the lower-priority thread that ran longest
        # while the victim waited.
        blocker_key, blocker_secs = max(
            wait["blockers"].items(), key=lambda item: item[1])
        blocker = threads.get(blocker_key)
        metrics = {
            "ready_wait_us": wait_us,
            "threshold_us": _us(th.inversion_min_sec),
            "high_priority": victim.ready_prio,
            "high_pid": victim.pid,
            "high_tid": victim.tid,
            "low_pid": blocker_key[0],
            "low_tid": blocker_key[1],
        }
        if blocker is not None and blocker.prio is not None:
            metrics["low_priority"] = blocker.prio
        evidence = [
            f"t=0x{wait['ready_cycles']:016x}: thread "
            f"({_label(victim, process_names)}) became READY",
            f"t=0x{wait['run_cycles']:016x}: same thread started RUNNING "
            f"after {_fmt_us(wait_us)}",
            f"low-priority thread (pid {blocker_key[0]}, "
            f"tid {blocker_key[1]}) ran for {_fmt_us(inv_us)} during the wait",
        ]
        if wait["blocked_on_mutex"]:
            evidence.append(
                "victim thread was blocked on a mutex (THMUTEX) before "
                "the wait")
        else:
            evidence.append(
                "victim thread was not observed blocked on a mutex (THMUTEX) "
                "before the wait")
        evidence.append(
            "No mutex id is recorded by traceprinter for THMUTEX events, "
            "so the blocking mutex is not identified by the trace itself.")
        findings.append(Finding(
            id=ids.next("priority-inversion"),
            type="priority-inversion",
            severity="critical",
            title=f"Priority inversion: {_label(victim, process_names)} "
                  f"blocked by lower-priority thread",
            summary=(
                f"High-priority thread (priority {victim.ready_prio}) was "
                f"READY for {_fmt_us(wait_us)} while low-priority thread "
                f"(pid {blocker_key[0]}, tid {blocker_key[1]}) kept running."
            ),
            thread=_thread_dict(victim, process_names),
            metrics=metrics,
            evidence=evidence,
        ))
    return findings


def _ready_latency_findings(ready_latencies: dict, th: Thresholds,
                            ids: _IdAllocator, threads: dict,
                            process_names: dict) -> list:
    findings = []
    for key, samples in sorted(ready_latencies.items()):
        worst = max(samples)
        if worst < th.ready_warn_sec:
            continue
        p50 = _percentile(samples, 50)
        p95 = _percentile(samples, 95)
        thread = threads[key]
        over = sum(1 for sample in samples if sample >= th.ready_warn_sec)
        findings.append(Finding(
            id=ids.next("ready-latency"),
            type="ready-latency",
            severity="high" if p95 >= th.ready_high_sec else "medium",
            title=f"READY-to-RUNNING latency over budget for "
                  f"{_label(thread, process_names)}",
            summary=(
                f"Thread READY-to-RUNNING delay: p50 {_fmt_us(_us(p50))}, "
                f"p95 {_fmt_us(_us(p95))}, worst {_fmt_us(_us(worst))} over "
                f"{len(samples)} samples, against a "
                f"{_fmt_us(_us(th.ready_warn_sec))} budget."
            ),
            thread=_thread_dict(thread, process_names),
            metrics={
                "p50_us": _us(p50),
                "p95_us": _us(p95),
                "max_us": _us(worst),
                "threshold_us": _us(th.ready_warn_sec),
                "count": len(samples),
            },
            evidence=[
                f"p95 READY-to-RUNNING latency "
                f"{_fmt_us(_us(p95))} over {len(samples)} samples",
                f"worst case {_fmt_us(_us(worst))}; {over} sample(s) over "
                f"the {_fmt_us(_us(th.ready_warn_sec))} budget",
            ],
        ))
    return findings


def _irq_id(ev) -> str:
    """Interrupt number from an INT_ENTR/INT_EXIT event.

    The number is usually the event field itself (``INT_ENTR :7``);
    ``int:``/``irq:`` parameters are accepted too when present.
    """
    for key in ("int", "irq", "interrupt", "id"):
        value = ev.params.get(key)
        if value is not None:
            return value
    if ev.cls in ("INT_ENTR", "INT_EXIT") and ev.event:
        return ev.event
    return ev.args[0] if ev.args else "?"


def _interrupt_findings(irq_worst: dict, irq_durations: dict,
                        th: Thresholds, ids: _IdAllocator) -> list:
    findings = []
    for irq in sorted(irq_worst, key=str):
        worst, start_cycles, end_cycles = irq_worst[irq]
        if worst < th.irq_warn_sec:
            continue
        durations = irq_durations[irq]
        mean = sum(durations) / len(durations)
        findings.append(Finding(
            id=ids.next("interrupt-latency"),
            type="interrupt-latency",
            severity="high" if worst >= th.irq_high_sec else "medium",
            title=f"Long interrupt handler: IRQ {irq} ran for "
                  f"{_fmt_us(_us(worst))}",
            summary=(
                f"Interrupt {irq} handler ran for {_fmt_us(_us(worst))} "
                f"between INT_ENTR and INT_EXIT."
            ),
            thread={},
            metrics={
                "duration_us": _us(worst),
                "interrupt_number": irq,
                "threshold_us": _us(th.irq_warn_sec),
                "count": len(durations),
            },
            evidence=[
                f"INT_ENTR {irq} at t=0x{start_cycles:016x}, "
                f"INT_EXIT {irq} at t=0x{end_cycles:016x} "
                f"({_fmt_us(_us(worst))} later)",
                f"{len(durations)} occurrence(s), mean "
                f"{_fmt_us(_us(mean))}",
            ],
        ))
    return findings


def _churn_findings(duration: float, creates: dict, destroys: dict,
                    lifetimes: dict, short_lived: dict,
                    th: Thresholds, ids: _IdAllocator) -> list:
    findings = []
    if duration <= 0:
        return findings
    for pid, count in sorted(creates.items(), key=lambda item: -item[1]):
        rate = count / duration
        short = short_lived.get(pid, 0)
        if rate < th.churn_warn_per_sec and short < 5:
            continue
        evidence = [
            f"{count} THCREATE and {destroys.get(pid, 0)} THDESTROY events "
            f"for pid {pid} in {_fmt_us(_us(duration))}",
        ]
        lives = lifetimes.get(pid, [])
        if lives:
            avg = sum(lives) / len(lives)
            evidence.append(
                f"created threads live for {_fmt_us(_us(avg))} on average "
                f"before being destroyed")
        if short:
            evidence.append(
                f"{short} thread(s) lived less than "
                f"{_fmt_us(_us(th.short_lived_sec))}")
        findings.append(Finding(
            id=ids.next("thread-churn"),
            type="thread-churn",
            severity="high" if rate >= th.churn_high_per_sec else "medium",
            title=f"Thread churn: {count} create/destroy cycles in "
                  f"{_fmt_us(_us(duration))} for pid {pid}",
            summary=(
                f"{count} thread create/destroy events in a "
                f"{_fmt_us(_us(duration))} window "
                f"({rate:.1f} per second)."
            ),
            thread={"pid": pid},
            metrics={
                "count": count,
                "rate_per_s": round(rate, 2),
            },
            evidence=evidence,
        ))
    return findings


def _cpu_usage_findings(threads: dict, duration: float, th: Thresholds,
                        ids: _IdAllocator, process_names: dict) -> list:
    """Info findings for threads using >50% of one CPU's wall time."""
    findings = []
    if duration <= 0:
        return findings
    best_per_cpu: dict = {}  # cpu -> (share, thread)
    for thread in threads.values():
        for cpu, cpu_time in thread.cpu_time_by_cpu.items():
            share = cpu_time / duration
            current = best_per_cpu.get(cpu)
            if current is None or share > current[0]:
                best_per_cpu[cpu] = (share, thread)
    for cpu in sorted(best_per_cpu):
        share, thread = best_per_cpu[cpu]
        if share < th.cpu_share_info:
            continue
        pct = round(share * 100, 1)
        findings.append(Finding(
            id=ids.next("cpu-usage"),
            type="cpu-usage",
            severity="info",
            title=f"CPU share: {_label(thread, process_names)} used "
                  f"{pct}% of CPU {cpu}",
            summary=(
                f"Thread {_label(thread, process_names)} consumed {pct}% "
                f"of CPU {cpu} time in this trace."
            ),
            thread=_thread_dict(thread, process_names),
            metrics={"cpu_percent": pct, "cpu": cpu},
            evidence=[
                f"thread was THRUNNING for {pct}% of sampled CPU {cpu} time",
            ],
        ))
    return findings


def _build_stats(trace: TraceData, threads: dict, process_names: dict,
                 ready_latencies: dict, irq_durations: dict,
                 creates: dict, destroys: dict,
                 irq_unmatched_exits: int, duration: float) -> dict:
    all_samples = [s for samples in ready_latencies.values() for s in samples]
    ready_stats = {}
    if all_samples:
        ready_stats = {
            "p50": _us(_percentile(all_samples, 50)),
            "p95": _us(_percentile(all_samples, 95)),
            "max": _us(max(all_samples)),
        }
    per_thread_latency = {}
    for key, samples in sorted(ready_latencies.items()):
        per_thread_latency[f"{key[0]}/{key[1]}"] = {
            "count": len(samples),
            "p50_us": _us(_percentile(samples, 50)),
            "p95_us": _us(_percentile(samples, 95)),
            "max_us": _us(max(samples)),
        }
    cpu_by_thread = {
        f"{key[0]}/{key[1]}": round(t.cpu_time, 6)
        for key, t in sorted(threads.items())
        if t.cpu_time > 0
    }
    cpu_by_process: dict = {}
    for key, t in threads.items():
        if t.cpu_time > 0:
            cpu_by_process[key[0]] = cpu_by_process.get(key[0], 0.0) + t.cpu_time
    irq_stats = {
        str(irq): {
            "count": len(durations),
            "max_us": _us(max(durations)),
            "mean_us": _us(sum(durations) / len(durations)),
        }
        for irq, durations in sorted(irq_durations.items(), key=lambda kv: str(kv[0]))
    }
    return {
        "threads_seen": len(threads),
        "processes_seen": len(process_names),
        "duration_sec": round(duration, 6),
        "ready_latency_us": ready_stats,
        "ready_latency_per_thread_us": per_thread_latency,
        "cpu_time_per_thread_sec": dict(
            sorted(cpu_by_thread.items(), key=lambda item: -item[1])[:10]
        ),
        "cpu_time_per_process_sec": {
            str(pid): round(total, 6)
            for pid, total in sorted(cpu_by_process.items(),
                                     key=lambda item: -item[1])
        },
        "interrupt_stats": irq_stats,
        "interrupt_unmatched_exits": irq_unmatched_exits,
        "thread_creates_per_pid": creates,
        "thread_destroys_per_pid": destroys,
        "parser_skipped_lines": trace.skipped_lines,
    }
