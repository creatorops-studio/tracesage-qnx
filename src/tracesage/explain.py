"""Rule-based explanations — the offline fallback for the LLM layer.

This is what makes TraceSage usable with no API key and no network: every
finding gets a concrete, numbers-driven explanation and a fix list built
from the finding's own ``metrics``/``evidence``. The Gemini layer
(:mod:`tracesage.llm`) only *replaces* these texts when the API answers
successfully; on any failure it keeps the rule-based text and records a
warning, so the report is never empty.

Design rules for this module:
* Never invent a number. Every figure quoted comes from ``finding.metrics``
  (or is explicitly labelled as a typical value, e.g. "a common budget").
* Never invent a mutex id, thread name or file name — see the QA Q2 note
  in :mod:`tracesage.findings`. If ``metrics`` has no ``mutex``, say the
  mutex is not identified by the trace.
* Keep advice QNX-specific where it matters: QNX scheduling is
  priority-preemptive with FIFO / round-robin policies, mutexes support
  priority inheritance (``PTHREAD_PRIO_INHERIT``), ISRs should defer work
  to a thread, and adaptive partitioning bounds CPU hogs. Generic advice
  ("make it faster") is not useful to a QNX developer.
* Keep each explanation to 2–4 short sentences plus a fix list of 2–5
  concrete steps. This text goes verbatim into the HTML report.
"""

from __future__ import annotations

from .findings import Finding


def _num(metrics: dict, *keys, default=None):
    """First present metric value among ``keys`` (tolerates naming drift)."""
    for key in keys:
        value = metrics.get(key)
        if value is not None:
            return value
    return default


def _fmt_us(value) -> str:
    """Format a microsecond value readably (us, or ms when large)."""
    if value is None:
        return "unknown"
    try:
        value = float(value)
    except (TypeError, ValueError):
        return str(value)
    if value >= 10_000:
        return f"{value / 1000:,.1f} ms"
    if value == int(value):
        return f"{int(value):,} us"
    return f"{value:,.1f} us"


def _thread_label(finding: Finding) -> str:
    thread = finding.thread or {}
    pid, tid = thread.get("pid"), thread.get("tid")
    name = thread.get("name")
    if name:
        return f"{name} (pid {pid}, tid {tid})"
    if pid is not None and tid is not None:
        return f"pid {pid}, tid {tid}"
    if pid is not None:
        return f"pid {pid}"
    return "the affected thread"


def explain_priority_inversion(finding: Finding) -> tuple[str, list]:
    m = finding.metrics
    wait = _num(m, "ready_wait_us", "blocked_us", "duration_us")
    high_prio = _num(m, "high_priority")
    low_prio = _num(m, "low_priority")
    high = f"priority {high_prio}" if high_prio is not None else "high priority"
    low = f"priority {low_prio}" if low_prio is not None else "lower priority"
    mutex = m.get("mutex")
    mutex_sentence = (
        f"The low-priority thread holds mutex {mutex}."
        if mutex
        else "The trace does not identify which mutex the low-priority "
        "thread holds (traceprinter records THMUTEX without a mutex id), "
        "so the blocking mutex must be confirmed from the code — the "
        "evidence below shows the thread that was in the mutex-wait state."
    )
    explanation = (
        f"This is a classic priority inversion: a {high} thread "
        f"({ _thread_label(finding)}) was READY to run for {_fmt_us(wait)} "
        f"but a {low} thread kept running instead. {mutex_sentence} "
        "On QNX the scheduler is strictly priority-preemptive, so the "
        "high-priority thread cannot preempt a lower-priority thread that "
        "is already running — it can only wait until that thread blocks or "
        "gives up the CPU. While the low-priority thread is itself "
        "preempted by medium-priority threads, the high-priority thread "
        "stays blocked, and the delay becomes unbounded."
    )
    fix = [
        "Enable priority inheritance on the mutex: create it with "
        "pthread_mutexattr_setprotocol(&attr, PTHREAD_PRIO_INHERIT) so the "
        "holder is temporarily boosted to the waiter's priority.",
        "Shorten the critical section: move any blocking call, logging, or "
        "message-passing out of the code that runs while the mutex is held.",
        "Check whether medium-priority threads are preempting the mutex "
        "holder — if so, raise the holder's priority or lower theirs so "
        "the critical section finishes promptly.",
        "If the shared data allows it, replace the mutex with a lock-free "
        "pattern (single-producer queue, atomic flag) to remove the "
        "blocking entirely.",
    ]
    return explanation, fix


def explain_ready_latency(finding: Finding) -> tuple[str, list]:
    m = finding.metrics
    p95 = _num(m, "p95_us", "p95")
    max_lat = _num(m, "max_us", "max_latency_us")
    threshold = _num(m, "threshold_us", "threshold")
    over = ""
    if threshold is not None and max_lat is not None:
        try:
            over = f", {float(max_lat) / float(threshold):.1f}x the {_fmt_us(threshold)} budget"
        except (TypeError, ValueError, ZeroDivisionError):
            over = ""
    explanation = (
        f"Thread {_thread_label(finding)} took too long to get the CPU "
        f"after becoming READY: p95 {_fmt_us(p95)}, worst case "
        f"{_fmt_us(max_lat)}{over}. On a real-time system this is a missed "
        "deadline in the making — the work was ready, but higher-priority "
        "runnable threads, interrupt handling, or a saturated CPU kept it "
        "waiting. The p95 (not just the worst case) is high, so this is a "
        "systematic delay, not a one-off spike."
        if p95 is not None
        else f"Thread {_thread_label(finding)} took {_fmt_us(max_lat)} to get "
        f"the CPU after becoming READY{over}. On a real-time system this "
        "is a missed deadline in the making — the work was ready, but "
        "higher-priority runnable threads, interrupt handling, or a "
        "saturated CPU kept it waiting."
    )
    fix = [
        "List the threads that were RUNNING during the worst delays "
        "(see the evidence) and check their priorities: a thread that "
        "should be lower than this one may be running at too high a priority.",
        "If the CPU is saturated, move the thread to its own core with a "
        "runmask, or use adaptive partitioning to guarantee it a CPU share.",
        "Shorten the work done by higher-priority threads between wake-up "
        "and completion — split long computations so the scheduler gets a "
        "chance to run this thread.",
        "If the delay comes from interrupts, see the interrupt-latency "
        "findings: move work out of ISRs into a thread that runs at a "
        "controlled priority.",
    ]
    return explanation, fix


def explain_interrupt_latency(finding: Finding) -> tuple[str, list]:
    m = finding.metrics
    duration = _num(m, "duration_us", "max_us", "max_latency_us")
    intr = _num(m, "interrupt_number", "interrupt", "irq")
    intr_label = f"interrupt {intr}" if intr is not None else "an interrupt handler"
    explanation = (
        f"The handler for {intr_label} ran for {_fmt_us(duration)} between "
        "INT_ENTR and INT_EXIT. Interrupt handlers run with preemption "
        "disabled for other work at the same level, so a long handler "
        "delays every thread that needs the CPU — including high-priority "
        "threads — for the whole duration. A handler that long usually "
        "means real work (copying data, processing a queue, logging) is "
        "happening inside the ISR instead of in a thread."
    )
    fix = [
        "Keep the ISR minimal: acknowledge the hardware, wake the "
        "interrupt-handling thread (InterruptWait / pulse), and return. "
        "Move all data processing into that thread.",
        "Give the interrupt-handling thread a priority just above the "
        "threads whose deadlines matter, and no higher — otherwise it "
        "becomes a new source of delay for everything else.",
        "If the handler must copy data, copy only what is needed to "
        "unblock the hardware, and process the rest later in the thread.",
        "Re-measure after the change: the INT_ENTR->INT_EXIT time should "
        "drop to a few microseconds on QNX; anything in the hundreds of "
        "microseconds still deserves investigation.",
    ]
    return explanation, fix


def explain_thread_churn(finding: Finding) -> tuple[str, list]:
    m = finding.metrics
    count = _num(m, "count", "creates", "events")
    rate = _num(m, "rate_per_s")
    rate_text = f" ({rate:,.1f} per second)" if isinstance(rate, (int, float)) else ""
    explanation = (
        f"The trace shows {count} thread create/destroy events{rate_text}. "
        "Creating and destroying threads is expensive on any OS — each "
        "cycle allocates a stack, registers the thread with the kernel, "
        "and forces the scheduler to re-evaluate — and on a real-time "
        "system it also makes timing unpredictable, because the cost of "
        "spawning a thread lands exactly when the work is most urgent. "
        "A steady churn pattern almost always means a thread is being "
        "created per job instead of being reused."
    )
    fix = [
        "Use a fixed thread pool: create the worker threads once at "
        "startup and hand them jobs through a message queue or condition "
        "variable instead of spawning a thread per job.",
        "If the churn comes from a library, check whether it offers a "
        "pool or reuse option, or wrap it so one persistent thread owns "
        "the calls.",
        "Set explicit stack sizes for pool threads (pthread_attr_setstacksize) "
        "so the pool's memory use stays bounded and predictable.",
    ]
    return explanation, fix


def explain_cpu_usage(finding: Finding) -> tuple[str, list]:
    m = finding.metrics
    pct = _num(m, "cpu_percent", "percent")
    pct_text = f"{pct:.1f}% of CPU time" if isinstance(pct, (int, float)) else "a large share of CPU time"
    explanation = (
        f"Thread {_thread_label(finding)} consumed {pct_text} in this "
        "trace. This is informational, not an error by itself — a busy "
        "worker is expected to use CPU. It matters when the thread's "
        "priority is high enough to starve other work, or when the share "
        "is unexpected for what the thread is supposed to do (for example "
        "a thread that should be mostly blocked on a message)."
    )
    fix = [
        "Compare the share with the thread's job: if it should be idle "
        "most of the time, profile what it is actually doing while RUNNING.",
        "If a high-priority thread is consuming most of the CPU, check "
        "for a busy loop — a thread that never blocks will starve "
        "everything below it on QNX.",
        "Consider adaptive partitioning to cap the thread's CPU share so "
        "lower-priority work still gets its guaranteed budget.",
    ]
    return explanation, fix


def explain_generic(finding: Finding) -> tuple[str, list]:
    explanation = (
        f"{finding.summary} This finding is reported with the evidence "
        "below; no type-specific guidance is available for this finding "
        "type, so start from the evidence — the threads, times and "
        "measurements listed there are what an engineer would use to "
        "decide the next step."
    )
    fix = [
        "Read the evidence lines: they name the threads and the exact "
        "times the problem was observed.",
        "Reproduce the situation with a longer trace if the evidence is "
        "thin — a single occurrence may be noise, a repeating pattern is not.",
    ]
    return explanation, fix


_EXPLAINERS = {
    "priority-inversion": explain_priority_inversion,
    "ready-latency": explain_ready_latency,
    "interrupt-latency": explain_interrupt_latency,
    "thread-churn": explain_thread_churn,
    "cpu-usage": explain_cpu_usage,
}


def explain_finding(finding: Finding) -> Finding:
    """Fill ``explanation``/``fix`` on a finding, in place. Returns it."""
    explainer = _EXPLAINERS.get(finding.type, explain_generic)
    explanation, fix = explainer(finding)
    finding.explanation = explanation
    finding.fix = fix
    finding.explanation_source = "rule-based"
    return finding


def explain_all(result) -> object:
    """Apply the rule-based explainer to every finding in a result."""
    for finding in result.findings:
        explain_finding(finding)
    return result
