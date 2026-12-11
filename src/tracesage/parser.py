"""TraceSage for QNX — parser for QNX ``traceprinter`` text output.

Reads the text produced by QNX SDP 8.0 ``traceprinter`` from a ``.kev``
kernel trace (captured on the target with ``tracelogger``) and turns it
into structured :class:`TraceData`.

Documented input format (QNX 8.0 docs, "Using traceprinter and
interpreting the output")::

    TRACEPRINTER version 1.02
    -- HEADER FILE INFORMATION --
    TRACE_CYCLES_PER_SEC: 1000000000
    TRACE_CPU_NUM: 1
    TRACE_SYSNAME:: QNX
    ...
    -- KERNEL EVENTS --
    t:0x4f81e320 CPU:00 THREAD :THRUNNING pid:1 tid:1

Default event format string: ``"t:0x%08c CPU:%02C %-16Z:%-18z"``.

Notes on what the parser deliberately does NOT assume (see
``docs/TRACE-FORMAT.md``):

* The ``traceprinter`` version string is recorded but never hard-coded;
  it changes between SDP releases.
* ``priority:``/``policy:`` appear on THREAD events only when the trace
  was captured in wide mode (``tracelogger -w``). A file without them
  still parses; :attr:`TraceData.has_priority` is False and the
  priority-inversion detector reports that instead of guessing.
* ``THREAD :THMUTEX`` carries only ``pid``/``tid`` — no mutex id.
  The parser keeps exactly what the file says.
* Event parameter counts vary between fast/wide mode, and
  ``PROCESS :PROCCREATE_NAME`` parameters may arrive on continuation
  lines. Parameters are parsed generically (``key:value`` tokens) and
  continuation lines are merged into the previous event.
* Unparsable lines are skipped with a warning, never a crash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

__all__ = [
    "TraceEvent",
    "TraceData",
    "ParseError",
    "parse_text",
    "parse_file",
]

# Maximum number of individual warnings kept; the rest are only counted.
_MAX_WARNINGS = 50

_VERSION_RE = re.compile(r"^TRACEPRINTER\s+version\s+(\S+)\s*$")
_EVENT_RE = re.compile(
    r"^t:(0x[0-9a-fA-F]+|\d+)\s+CPU:(\d+)\s+(\S+)\s+:(\S+)\s*(.*)$"
)
_SECTION_RE = re.compile(r"^--\s+(.+?)\s+--\s*$")
_HEADER_KV_RE = re.compile(r"^([A-Z0-9_]+)\s*:\s*(.*)$")
_PARAM_RE = re.compile(r"([A-Za-z0-9_]+):(\S+)")
# A line that is only ``key:value`` tokens (a parameter continuation line).
_CONTINUATION_RE = re.compile(r"^(?:[A-Za-z0-9_]+:\S+\s*)+$")

# THREAD events that mean "this thread stopped running".
BLOCKING_THREAD_EVENTS = frozenset(
    {
        "THSTOPPED",
        "THMUTEX",
        "THSEM",
        "THCONDVAR",
        "THSEND",
        "THRECEIVE",
        "THREPLY",
        "THNANOSLEEP",
        "THSIGSUSPEND",
        "THSIGWAITINFO",
        "THJOIN",
        "THINTR",
        "THWAITPAGE",
        "THNET_SEND",
        "THNET_REPLY",
        "THDESTROY",
        "THDEAD",
    }
)


class ParseError(ValueError):
    """Raised when the input cannot be parsed as traceprinter output at all."""


@dataclass
class TraceEvent:
    """One kernel event line."""

    cycles: int
    cpu: int
    cls: str
    event: str
    params: dict
    args: list
    raw: str
    line_no: int
    time_sec: float | None = None

    def get_int(self, key: str) -> int | None:
        """Return an integer parameter, or None if absent/unparsable."""
        value = self.params.get(key)
        if value is None:
            return None
        try:
            return int(value, 0)
        except ValueError:
            return None

    @property
    def pid(self) -> int | None:
        return self.get_int("pid")

    @property
    def tid(self) -> int | None:
        return self.get_int("tid")

    @property
    def priority(self) -> int | None:
        """Thread priority (wide mode only, ``tracelogger -w``)."""
        return self.get_int("priority")

    @property
    def thread_key(self) -> tuple | None:
        """``(pid, tid)`` for THREAD events, else None."""
        if self.cls != "THREAD":
            return None
        pid, tid = self.pid, self.tid
        if pid is None or tid is None:
            return None
        return (pid, tid)


@dataclass
class TraceData:
    """A parsed traceprinter text file."""

    version: str | None = None
    header: dict = field(default_factory=dict)
    cycles_per_sec: int | None = None
    cpu_count: int | None = None
    events: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    skipped_lines: int = 0

    @property
    def has_priority(self) -> bool:
        """True if any THREAD event carries a ``priority:`` parameter."""
        return any(
            ev.cls == "THREAD" and ev.priority is not None for ev in self.events
        )

    @property
    def duration_sec(self) -> float | None:
        """Trace span in seconds, or None without a cycles-per-second base."""
        if not self.events or self.cycles_per_sec is None:
            return None
        return (self.events[-1].cycles - self.events[0].cycles) / self.cycles_per_sec

    @property
    def thread_keys(self) -> set:
        return {
            ev.thread_key for ev in self.events if ev.thread_key is not None
        }


def _parse_params(text: str) -> tuple[dict, list]:
    """Parse ``key:value`` tokens; anything else goes to ``args``."""
    params: dict = {}
    args: list = []
    for token in text.split():
        match = _PARAM_RE.fullmatch(token)
        if match:
            params[match.group(1)] = match.group(2)
        else:
            args.append(token)
    return params, args


def parse_text(text: str) -> TraceData:
    """Parse traceprinter text. Never raises on malformed lines.

    Lines that cannot be understood are skipped and counted in
    :attr:`TraceData.skipped_lines` (with a warning each, up to a cap).
    """
    data = TraceData()
    if not text.strip():
        data.warnings.append("input is empty: no header, no events")
        return data

    section: str | None = None
    last_event: TraceEvent | None = None
    first_cycles: int | None = None

    def warn(message: str) -> None:
        if len(data.warnings) < _MAX_WARNINGS:
            data.warnings.append(message)
        data.skipped_lines += 1

    for line_no, raw_line in enumerate(text.splitlines(), start=1):
        line = raw_line.strip()
        if not line:
            continue

        version_match = _VERSION_RE.match(line)
        if version_match:
            data.version = version_match.group(1)
            continue

        section_match = _SECTION_RE.match(line)
        if section_match:
            section = section_match.group(1).strip().upper()
            last_event = None
            continue

        if section == "HEADER FILE INFORMATION":
            header_match = _HEADER_KV_RE.match(line)
            if header_match:
                key = header_match.group(1)
                value = header_match.group(2).strip()
                # Values are written as ``KEY:: value`` in some dumps.
                if value.startswith(":"):
                    value = value[1:].strip()
                data.header[key] = value
            else:
                warn(f"line {line_no}: unparsable header line: {line!r}")
            continue

        event_match = _EVENT_RE.match(line)
        if event_match:
            cycles_text, cpu_text, cls, event, rest = event_match.groups()
            try:
                cycles = int(cycles_text, 0)
                cpu = int(cpu_text)
            except ValueError:
                warn(f"line {line_no}: bad timestamp/cpu: {line!r}")
                continue
            params, args = _parse_params(rest)
            ev = TraceEvent(
                cycles=cycles,
                cpu=cpu,
                cls=cls,
                event=event,
                params=params,
                args=args,
                raw=raw_line.rstrip("\n"),
                line_no=line_no,
            )
            data.events.append(ev)
            last_event = ev
            if first_cycles is None:
                first_cycles = cycles
            continue

        # Parameter continuation line (e.g. PROCCREATE_NAME split over
        # two lines): merge into the previous event.
        if last_event is not None and _CONTINUATION_RE.match(line):
            params, args = _parse_params(line)
            last_event.params.update(params)
            last_event.args.extend(args)
            continue

        warn(f"line {line_no}: skipped: {line!r}")
        last_event = None

    # Header-derived values.
    cps = data.header.get("TRACE_CYCLES_PER_SEC")
    if cps is not None:
        try:
            data.cycles_per_sec = int(cps)
        except ValueError:
            data.warnings.append(
                f"TRACE_CYCLES_PER_SEC is not an integer: {cps!r}; "
                "timestamps stay in raw cycles"
            )
    cpu_num = data.header.get("TRACE_CPU_NUM")
    if cpu_num is not None:
        try:
            data.cpu_count = int(cpu_num)
        except ValueError:
            pass

    if data.cycles_per_sec:
        for ev in data.events:
            ev.time_sec = (ev.cycles - first_cycles) / data.cycles_per_sec

    if not data.events:
        data.warnings.append("no kernel events found in input")

    return data


def parse_file(path: str) -> TraceData:
    """Parse a traceprinter text file from disk."""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as handle:
            return parse_text(handle.read())
    except OSError as exc:
        raise ParseError(f"cannot read trace file {path!r}: {exc}") from exc
