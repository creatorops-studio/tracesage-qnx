"""TraceSage for QNX — synthetic traceprinter-format trace generator.

Produces deterministic, documented-format ``traceprinter`` text for
testing and demo use, without needing a QNX target. Every scenario is
built only from event classes/names documented in the QNX 8.0
traceprinter docs (see ``docs/TRACE-FORMAT.md``):

* ``PROCESS :PROCCREATE_NAME`` with ``ppid``/``pid``/``name``
* ``THREAD``: ``THCREATE``, ``THREADY``, ``THRUNNING``, ``THSTOPPED``,
  ``THMUTEX``, ``THDESTROY``
* ``INT_ENTR`` / ``INT_EXIT`` with an interrupt number
* ``CONTROL :TIME``

All generated traces use wide mode (``priority:``/``policy:`` on
THREAD events) — the recommended capture is
``tracelogger -w -s 3 -f run.kev``.

Scenarios:

* ``healthy`` — threads run in priority order, short READY waits,
  short interrupts. The analyzer should report no findings.
* ``priority-inversion`` — a prio-50 thread waits ~200 ms READY while
  a prio-20 thread burns CPU and a prio-10 thread holds the mutex
  (victim last blocked on ``THMUTEX``).
* ``deadline-miss`` — a prio-50 thread repeatedly waits ~12 ms
  READY→RUNNING because a prio-60 thread overruns (legitimate
  higher-priority work, so this is a latency problem, not an
  inversion), plus one 800 us interrupt handler.
* ``thread-churn`` — one process creates/destroys 30 short-lived
  threads in ~0.5 s (extra scenario beyond the three in DECISION.md,
  added so the churn detector has a test case).

Generated files are SYNTHETIC. Anything that ships them must say so
in the README — a synthetic trace is a test fixture, not a real QNX
measurement.
"""

from __future__ import annotations

__all__ = ["generate", "SCENARIOS"]

SCENARIOS = ("healthy", "priority-inversion", "deadline-miss", "thread-churn")

_DEFAULT_CYCLES_PER_SEC = 1_000_000_000  # 1 cycle = 1 ns (keeps the math clear)
_START_CYCLES = 0x10000000


class _Emitter:
    """Appends traceprinter-format lines with a running cycle clock."""

    def __init__(self, cycles_per_sec: int) -> None:
        self.cycles_per_sec = cycles_per_sec
        self.now = _START_CYCLES
        self.lines: list = []

    def advance_us(self, microseconds: float) -> None:
        self.now += int(microseconds * self.cycles_per_sec / 1_000_000)

    def emit(self, cpu: int, cls: str, event: str, params: str = "") -> None:
        suffix = f" {params}" if params else ""
        self.lines.append(
            f"t:0x{self.now:08x} CPU:{cpu:02d} {cls:<16}:{event:<18}{suffix}"
        )

    def thread(self, event: str, pid: int, tid: int,
               priority: int | None = None, policy: int = 8) -> None:
        params = f"pid:{pid} tid:{tid}"
        if priority is not None:
            params += f" priority:{priority} policy:{policy}"
        self.emit(0, "THREAD", event, params)

    def interrupt(self, enter: bool, irq: int) -> None:
        # The interrupt number is the event field itself
        # (``INT_ENTR :7``), as in real traceprinter output.
        self.emit(0, "INT_ENTR" if enter else "INT_EXIT", str(irq))

    def run_thread(self, pid: int, tid: int, priority: int,
                   run_us: float, wait_us: float = 100) -> None:
        """READY, wait, RUNNING for ``run_us``, then STOPPED."""
        self.thread("THREADY", pid, tid, priority)
        self.advance_us(wait_us)
        self.thread("THRUNNING", pid, tid, priority)
        self.advance_us(run_us)
        self.thread("THSTOPPED", pid, tid, priority)


def _header(cycles_per_sec: int, scenario: str) -> list:
    return [
        "TRACEPRINTER version 1.02",
        "-- HEADER FILE INFORMATION --",
        "TRACE_SYSNAME:: QNX",
        "TRACE_SYS_RELEASE:: 8.0.0",
        "TRACE_SYS_VERSION:: 2026/01/01-00:00:00EDT",
        f"TRACE_CYCLES_PER_SEC: {cycles_per_sec}",
        "TRACE_CPU_NUM: 1",
        "TRACE_DATE: 2026-01-01 00:00:00",
        "TRACE_TRACELOGGER_ARGS: -w -s 3 -f run.kev",
        "TRACE_SYNTHETIC_SCENARIO: " + scenario,
        "-- KERNEL EVENTS --",
    ]


def _base_process(emitter: _Emitter, pid: int, name: str) -> None:
    emitter.emit(0, "PROCESS", "PROCCREATE_NAME",
                 f"ppid:1 pid:{pid} name:{name}")


def _healthy(emitter: _Emitter) -> None:
    pid = 100
    _base_process(emitter, pid, "sensor")
    # (tid, priority): high 50, mid 30, low 10.
    plan = [(1, 50, 400), (2, 30, 800), (3, 10, 1500)]
    for cycle in range(30):
        for tid, prio, run_us in plan:
            emitter.run_thread(pid, tid, prio, run_us, wait_us=150)
        if cycle % 10 == 9:
            emitter.interrupt(True, 4)
            emitter.advance_us(12)
            emitter.interrupt(False, 4)
    for tid, prio, _ in plan:
        emitter.thread("THDESTROY", pid, tid, prio)


def _priority_inversion(emitter: _Emitter) -> None:
    pid = 200
    _base_process(emitter, pid, "controller")
    low, mid, high = (3, 10), (2, 20), (1, 50)

    # Warm-up: normal priority-ordered execution.
    for tid, prio in (high, mid, low):
        emitter.run_thread(pid, tid, prio, 500, wait_us=100)

    # The inversion: low holds the mutex (RUNNING), high becomes READY
    # and then blocks on the mutex, mid burns CPU for ~200 ms while
    # high waits, then low runs briefly (releases) and high runs.
    emitter.thread("THRUNNING", pid, low[0], low[1])
    emitter.advance_us(200)
    emitter.thread("THREADY", pid, high[0], high[1])
    emitter.advance_us(50)
    emitter.thread("THMUTEX", pid, high[0], high[1])
    emitter.advance_us(50)
    emitter.thread("THSTOPPED", pid, low[0], low[1])
    emitter.thread("THRUNNING", pid, mid[0], mid[1])
    emitter.advance_us(200_000)  # mid hogs the CPU for 200 ms
    emitter.thread("THSTOPPED", pid, mid[0], mid[1])
    emitter.thread("THRUNNING", pid, low[0], low[1])
    emitter.advance_us(500)  # low releases the mutex
    emitter.thread("THSTOPPED", pid, low[0], low[1])
    emitter.thread("THRUNNING", pid, high[0], high[1])
    emitter.advance_us(400)
    emitter.thread("THSTOPPED", pid, high[0], high[1])

    # A second, shorter inversion (~5 ms) to exercise the threshold.
    emitter.thread("THRUNNING", pid, low[0], low[1])
    emitter.advance_us(100)
    emitter.thread("THREADY", pid, high[0], high[1])
    emitter.advance_us(50)
    emitter.thread("THMUTEX", pid, high[0], high[1])
    emitter.thread("THSTOPPED", pid, low[0], low[1])
    emitter.thread("THRUNNING", pid, mid[0], mid[1])
    emitter.advance_us(5_000)
    emitter.thread("THSTOPPED", pid, mid[0], mid[1])
    emitter.thread("THRUNNING", pid, low[0], low[1])
    emitter.advance_us(200)
    emitter.thread("THSTOPPED", pid, low[0], low[1])
    emitter.thread("THRUNNING", pid, high[0], high[1])
    emitter.advance_us(300)
    emitter.thread("THSTOPPED", pid, high[0], high[1])

    for tid, prio in (high, mid, low):
        emitter.thread("THDESTROY", pid, tid, prio)


def _deadline_miss(emitter: _Emitter) -> None:
    pid = 300
    _base_process(emitter, pid, "rt-app")
    # The delay here is caused by legitimate higher-priority work, not
    # by an inversion: a prio-60 thread overruns for ~12 ms while the
    # prio-50 thread waits. (If the hog ran at a LOWER priority than
    # the waiter, that would be a priority inversion instead — see the
    # priority-inversion scenario.)
    high, hog = (1, 50), (2, 60)
    for _ in range(6):
        emitter.thread("THREADY", pid, high[0], high[1])
        emitter.advance_us(100)
        emitter.thread("THRUNNING", pid, hog[0], hog[1])
        emitter.advance_us(12_000)
        emitter.thread("THSTOPPED", pid, hog[0], hog[1])
        emitter.thread("THRUNNING", pid, high[0], high[1])
        emitter.advance_us(400)
        emitter.thread("THSTOPPED", pid, high[0], high[1])
    # One long interrupt handler (800 us).
    emitter.interrupt(True, 7)
    emitter.advance_us(800)
    emitter.interrupt(False, 7)
    # A few short interrupts for contrast.
    for _ in range(3):
        emitter.interrupt(True, 7)
        emitter.advance_us(15)
        emitter.interrupt(False, 7)
    for tid, prio in (high, hog):
        emitter.thread("THDESTROY", pid, tid, prio)


def _thread_churn(emitter: _Emitter) -> None:
    pid = 400
    _base_process(emitter, pid, "worker-pool")
    # One stable real-time thread running normally throughout.
    emitter.thread("THREADY", pid, 1, 50)
    emitter.advance_us(100)
    emitter.thread("THRUNNING", pid, 1, 50)
    # 30 short-lived threads created and destroyed in ~0.5 s.
    for i in range(30):
        tid = 100 + i
        emitter.thread("THCREATE", pid, tid, 10)
        emitter.advance_us(50)
        emitter.thread("THREADY", pid, tid, 10)
        emitter.advance_us(50)
        emitter.thread("THRUNNING", pid, tid, 10)
        emitter.advance_us(150)
        emitter.thread("THDESTROY", pid, tid, 10)
        emitter.advance_us(15_000)
    emitter.thread("THSTOPPED", pid, 1, 50)
    emitter.thread("THDESTROY", pid, 1, 50)


_GENERATORS = {
    "healthy": _healthy,
    "priority-inversion": _priority_inversion,
    "deadline-miss": _deadline_miss,
    "thread-churn": _thread_churn,
}


def generate(scenario: str,
             cycles_per_sec: int = _DEFAULT_CYCLES_PER_SEC) -> str:
    """Generate a synthetic traceprinter-format trace for ``scenario``.

    Deterministic: the same scenario always produces the same text.
    Raises ValueError for an unknown scenario name.
    """
    if scenario not in _GENERATORS:
        raise ValueError(
            f"unknown scenario {scenario!r}; known: {', '.join(SCENARIOS)}")
    emitter = _Emitter(cycles_per_sec)
    lines = _header(cycles_per_sec, scenario)
    _GENERATORS[scenario](emitter)
    lines.extend(emitter.lines)
    return "\n".join(lines) + "\n"
