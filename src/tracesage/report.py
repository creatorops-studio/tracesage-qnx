"""Self-contained HTML report — one file, no server, no external resources.

The report must open correctly from disk on a reviewer's machine with no
network (QA will check this), so: inline CSS only, no ``<script>``, no
external fonts/images/CDN links, and every user-controlled string
(threads, titles, evidence) HTML-escaped. Severity is shown as a coloured
badge; findings are ordered worst-first; the "worst latencies" bar list
gives the timeline-at-a-glance that the DECISION.md scope asks for,
without duplicating the timeline-drawing approach of qnx-trace-lens
(our differentiator is the explanation + fix, not the chart).
"""

from __future__ import annotations

import html

from .findings import AnalysisResult, severity_rank

_CSS = """
body{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
margin:0 auto;max-width:960px;padding:24px;color:#1a1a1a;background:#fff}
h1{font-size:26px;margin:0 0 4px}h2{font-size:20px;margin:32px 0 8px}
p.sub{color:#555;margin:0 0 16px}.meta{color:#555;font-size:14px}
.cards{display:flex;gap:12px;flex-wrap:wrap;margin:16px 0}
.card{border:1px solid #ddd;border-radius:8px;padding:12px 16px;min-width:110px}
.card b{font-size:24px;display:block}
.badge{display:inline-block;padding:2px 10px;border-radius:999px;
font-size:13px;font-weight:700;color:#fff}
.critical{background:#b00020}.high{background:#d35400}.medium{background:#b7791f}
.low{background:#2e7d32}.info{background:#555}
.finding{border:1px solid #ddd;border-left:6px solid #888;border-radius:8px;
padding:16px;margin:16px 0}
.finding.critical{border-left-color:#b00020}.finding.high{border-left-color:#d35400}
.finding.medium{border-left-color:#b7791f}.finding.low{border-left-color:#2e7d32}
.finding.info{border-left-color:#555}
.finding h3{margin:0 0 6px;font-size:18px}
table{border-collapse:collapse;margin:8px 0}td,th{border:1px solid #ddd;
padding:6px 10px;text-align:left;font-size:14px}th{background:#f2f2f2}
ul{margin:8px 0}li{margin:4px 0}
.bar-row{display:flex;align-items:center;gap:8px;margin:6px 0;font-size:14px}
.bar-label{width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bar{height:14px;background:#2e7d32;border-radius:3px;min-width:2px}
.bar-value{color:#555;white-space:nowrap}
.source{font-size:13px;color:#555}
.warn{background:#fff3cd;border:1px solid #e6c200;border-radius:8px;padding:12px;margin:16px 0}
.ok{background:#e8f5e9;border:1px solid #2e7d32;border-radius:8px;padding:16px;margin:16px 0}
footer{color:#777;font-size:13px;margin-top:32px;border-top:1px solid #ddd;padding-top:12px}
"""

_SEVERITY_LABEL = {
    "critical": "Critical",
    "high": "High",
    "medium": "Medium",
    "low": "Low",
    "info": "Info",
}


def _esc(value) -> str:
    return html.escape("" if value is None else str(value), quote=True)


def _latency_bars(result: AnalysisResult) -> str:
    """Simple horizontal bars for findings that carry a worst-case latency."""
    rows = []
    for finding in result.sorted_findings():
        value = None
        for key in ("max_us", "max_latency_us", "ready_wait_us", "duration_us"):
            if isinstance(finding.metrics.get(key), (int, float)):
                value = float(finding.metrics[key])
                break
        if value is not None and value > 0:
            rows.append((finding, value))
    if not rows:
        return ""
    top = max(value for _, value in rows)
    parts = ["<h2>Worst latencies</h2>"]
    for finding, value in rows:
        width = max(2, int(value / top * 320))
        label = f"{finding.id} — {_esc(finding.title)}"
        shown = f"{value:,.0f} us" if value < 10_000 else f"{value / 1000:,.1f} ms"
        parts.append(
            f'<div class="bar-row"><span class="bar-label">{label}</span>'
            f'<span class="bar" style="width:{width}px"></span>'
            f'<span class="bar-value">{shown}</span></div>'
        )
    return "\n".join(parts)


def _finding_html(finding) -> str:
    thread = finding.thread or {}
    thread_text = ""
    if thread:
        bits = []
        if thread.get("name"):
            bits.append(f"name {_esc(thread['name'])}")
        if thread.get("pid") is not None:
            bits.append(f"pid {_esc(thread['pid'])}")
        if thread.get("tid") is not None:
            bits.append(f"tid {_esc(thread['tid'])}")
        if thread.get("priority") is not None:
            bits.append(f"priority {_esc(thread['priority'])}")
        thread_text = "<p class=\"meta\">Thread: " + ", ".join(bits) + "</p>"
    metrics_rows = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>"
        for k, v in finding.metrics.items()
    )
    metrics = (
        f"<table><tr><th>Metric</th><th>Value</th></tr>{metrics_rows}</table>"
        if metrics_rows
        else ""
    )
    evidence = (
        "<h4>Evidence</h4><ul>"
        + "".join(f"<li>{_esc(line)}</li>" for line in finding.evidence)
        + "</ul>"
        if finding.evidence
        else ""
    )
    fix = (
        "<h4>Suggested fix</h4><ol>"
        + "".join(f"<li>{_esc(step)}</li>" for step in finding.fix)
        + "</ol>"
        if finding.fix
        else ""
    )
    source_label = {
        "gemini": "Explanation by Gemini (AI)",
        "rule-based": "Explanation by built-in rules (offline)",
    }.get(finding.explanation_source, "Explanation not available")
    return f"""
<section class="finding { _esc(finding.severity.lower())}">
<h3>{_esc(finding.id)} — {_esc(finding.title)}
<span class="badge {_esc(finding.severity.lower())}">{_esc(_SEVERITY_LABEL.get(finding.severity.lower(), finding.severity))}</span></h3>
{thread_text}
<p>{_esc(finding.summary)}</p>
{metrics}
{evidence}
<h4>Explanation</h4>
<p>{_esc(finding.explanation) if finding.explanation else "No explanation available for this finding."}</p>
<p class="source">{_esc(source_label)}</p>
{fix}
</section>"""


def render_html(result: AnalysisResult, llm_mode: str = "rule-based") -> str:
    """Render a complete self-contained HTML document for a result."""
    counts = result.severity_counts()
    total = len(result.findings)
    origin = {"real": "Real QNX trace", "synthetic": "Synthetic sample trace",
              "unknown": "Trace of unknown origin"}.get(
        result.trace_origin, "Trace of unknown origin")
    warnings = (
        '<div class="warn"><strong>Warnings</strong><ul>'
        + "".join(f"<li>{_esc(w)}</li>" for w in result.warnings)
        + "</ul></div>"
        if result.warnings
        else ""
    )
    if total == 0:
        body = ('<div class="ok"><strong>No scheduling problems found.</strong> '
                "The trace shows no priority inversion, no READY→RUNNING "
                "latency over threshold, no long interrupt handler, and no "
                "abnormal thread churn.</div>")
    else:
        body = _latency_bars(result) + "\n".join(
            _finding_html(f) for f in result.sorted_findings()
        )
    stats_rows = "".join(
        f"<tr><td>{_esc(k)}</td><td>{_esc(v)}</td></tr>"
        for k, v in result.stats.items()
    )
    stats = (
        f"<h2>Trace statistics</h2><table>{stats_rows}</table>" if stats_rows else ""
    )
    cards = "".join(
        f'<div class="card"><b>{counts[name]}</b>{_SEVERITY_LABEL[name]}</div>'
        for name in ("critical", "high", "medium", "low", "info")
    )
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>TraceSage report — {_esc(result.source_file or "trace")}</title>
<style>{_CSS}</style></head>
<body>
<h1>TraceSage for QNX — analysis report</h1>
<p class="sub">Host-side analysis of a QNX 8.0 kernel trace (traceprinter text output).</p>
<p class="meta">Source: {_esc(result.source_file or "unknown")} &middot; { _esc(origin)}
&middot; {result.total_events:,} events &middot; {result.cpu_count} CPU(s)
&middot; Generated: {_esc(result.generated_at)} &middot; Explanations: {_esc(llm_mode)}</p>
<div class="cards">{cards}</div>
<p><strong>{total} finding(s)</strong>, worst severity:
<span class="badge {result.worst_severity()}">{_esc(_SEVERITY_LABEL.get(result.worst_severity(), "Info"))}</span></p>
{warnings}
{stats}
{body}
<footer>TraceSage for QNX — built for the QNX Global Hackathon 2026
(Developer Tooling &amp; Host Tools). Explanations labelled "Gemini" came
from the Gemini API; "built-in rules" explanations were generated offline
with no network and no API key. Findings are only as good as the trace:
a trace captured without <code>tracelogger -w</code> carries no thread
priorities, so the priority-inversion detector cannot run on it.</footer>
</body></html>
"""


def write_html(result: AnalysisResult, path: str, llm_mode: str = "rule-based") -> str:
    """Write the report to ``path`` and return the path."""
    with open(path, "w", encoding="utf-8") as handle:
        handle.write(render_html(result, llm_mode=llm_mode))
    return path
