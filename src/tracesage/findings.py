"""Shared data model: the contract between the analyzer (build agent 1)
and the LLM / report / CLI layers (build agent 2).

Agent 1's analyzer must return an :class:`AnalysisResult` built from
:class:`Finding` objects. The LLM layer, the HTML report and the CLI only
ever consume this model — they never touch raw trace events. That is what
lets the LLM/report/CLI layers be built and tested before the parser and
analyzer exist: a findings JSON file (see ``examples/findings-*.json``)
stands in for the analyzer output.

Finding types (``type`` field) — keep to this closed set so the rule-based
explainer and the HTML report can give type-specific advice:

    ``priority-inversion``  high-priority thread READY a long time while a
                            lower-priority thread RUNS (see QA Q2 note below)
    ``ready-latency``       READY -> RUNNING delay over threshold (deadline miss)
    ``interrupt-latency``   INT_ENTR -> INT_EXIT duration over threshold
    ``thread-churn``        repeated thread create/destroy
    ``cpu-usage``           informational per-thread / per-process CPU share

Severity ordering (worst first): critical > high > medium > low > info.

QA Q2 — where does mutex information come from?
-----------------------------------------------
A ``THREAD :THMUTEX`` event only carries ``pid``/``tid``; it does NOT name
the mutex. So a priority-inversion finding must NOT claim a mutex id it
does not have. Instead the analyzer should fill ``metrics`` with what it
really knows and put the reasoning in ``evidence``:

* if a ``KER_CALL`` MutexLock / ``KER_EXIT`` pair near the blocked interval
  names the mutex, put it in ``metrics["mutex"]`` and cite it in evidence;
* otherwise leave ``mutex`` out and say so in evidence, e.g.
  "low-priority thread entered THMUTEX state 12 us before the high-priority
  thread became READY; mutex identity not recorded by traceprinter".
  The rule-based explainer phrases the fix accordingly ("enable priority
  inheritance on the mutex the low-priority thread holds" — no invented id).

The same honesty rule applies everywhere: ``metrics`` holds measured
numbers only; anything inferred is labelled as such in ``evidence``.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timezone

FINDING_TYPES = (
    "priority-inversion",
    "ready-latency",
    "interrupt-latency",
    "thread-churn",
    "cpu-usage",
)

SEVERITIES = ("critical", "high", "medium", "low", "info")
_SEVERITY_RANK = {name: i for i, name in enumerate(SEVERITIES)}


def severity_rank(severity: str) -> int:
    """Sort key: 0 = most severe. Unknown severities sort last."""
    return _SEVERITY_RANK.get(str(severity).lower(), len(SEVERITIES))


@dataclass
class Finding:
    """One detected scheduling problem (or informational observation)."""

    id: str  # e.g. "PI-001", "RL-002" — stable within one report
    type: str  # one of FINDING_TYPES
    severity: str  # one of SEVERITIES
    title: str
    summary: str
    # Thread/process the finding is about, when known. Keys: pid, tid,
    # priority, name. All optional — a churn finding may have no single tid.
    thread: dict = field(default_factory=dict)
    # Measured numbers only (see module docstring). Values are JSON scalars.
    # Conventional keys per type (analyzer may add more, explainer reads
    # these when present): ready_wait_us, p50_us, p95_us, max_us,
    # threshold_us, duration_us, count, rate_per_s, cpu_percent,
    # high_priority, low_priority, high_pid, high_tid, low_pid, low_tid,
    # interrupt_number, mutex.
    metrics: dict = field(default_factory=dict)
    # Human-readable evidence lines, each citing what was actually observed.
    evidence: list = field(default_factory=list)
    # Filled in by the explanation layer (rule-based or Gemini):
    explanation: str = ""
    fix: list = field(default_factory=list)
    # "rule-based" | "gemini" | "" (not yet explained)
    explanation_source: str = ""

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "severity": self.severity,
            "title": self.title,
            "summary": self.summary,
            "thread": self.thread,
            "metrics": self.metrics,
            "evidence": self.evidence,
            "explanation": self.explanation,
            "fix": self.fix,
            "explanation_source": self.explanation_source,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "Finding":
        return cls(
            id=str(data.get("id", "")),
            type=str(data.get("type", "")),
            severity=str(data.get("severity", "info")).lower(),
            title=str(data.get("title", "")),
            summary=str(data.get("summary", "")),
            thread=dict(data.get("thread") or {}),
            metrics=dict(data.get("metrics") or {}),
            evidence=list(data.get("evidence") or []),
            explanation=str(data.get("explanation") or ""),
            fix=list(data.get("fix") or []),
            explanation_source=str(data.get("explanation_source") or ""),
        )


@dataclass
class AnalysisResult:
    """Everything the report/CLI need: findings + trace statistics."""

    source_file: str = ""
    # "real" (captured from QNX), "synthetic" (generated sample), "unknown"
    trace_origin: str = "unknown"
    cycles_per_sec: int = 0
    cpu_count: int = 0
    total_events: int = 0
    findings: list = field(default_factory=list)  # list[Finding]
    stats: dict = field(default_factory=dict)  # e.g. ready_latency_us {p50..}
    warnings: list = field(default_factory=list)  # e.g. "no priority fields: -w missing"
    generated_at: str = field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    def sorted_findings(self) -> list:
        """Findings worst severity first, then by id for stable output."""
        return sorted(self.findings, key=lambda f: (severity_rank(f.severity), f.id))

    def severity_counts(self) -> dict:
        counts = {name: 0 for name in SEVERITIES}
        for f in self.findings:
            counts[f.severity.lower()] = counts.get(f.severity.lower(), 0) + 1
        return counts

    def worst_severity(self) -> str:
        if not self.findings:
            return "info"
        return min((f.severity.lower() for f in self.findings), key=severity_rank)

    def to_dict(self) -> dict:
        return {
            "source_file": self.source_file,
            "trace_origin": self.trace_origin,
            "cycles_per_sec": self.cycles_per_sec,
            "cpu_count": self.cpu_count,
            "total_events": self.total_events,
            "findings": [f.to_dict() for f in self.findings],
            "stats": self.stats,
            "warnings": self.warnings,
            "generated_at": self.generated_at,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "AnalysisResult":
        return cls(
            source_file=str(data.get("source_file", "")),
            trace_origin=str(data.get("trace_origin", "unknown")),
            cycles_per_sec=int(data.get("cycles_per_sec") or 0),
            cpu_count=int(data.get("cpu_count") or 0),
            total_events=int(data.get("total_events") or 0),
            findings=[Finding.from_dict(f) for f in (data.get("findings") or [])],
            stats=dict(data.get("stats") or {}),
            warnings=list(data.get("warnings") or []),
            generated_at=str(
                data.get("generated_at") or datetime.now(timezone.utc).isoformat()
            ),
        )

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), indent=2)

    @classmethod
    def from_json(cls, text: str) -> "AnalysisResult":
        data = json.loads(text)
        if isinstance(data, dict) and isinstance(data.get("findings"), list):
            return cls.from_dict(data)
        if isinstance(data, list):  # bare list of findings also accepted
            return cls(findings=[Finding.from_dict(f) for f in data])
        raise ValueError("findings JSON must be an object with a 'findings' list")
