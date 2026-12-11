"""Gemini LLM layer (optional) — plain-language explanations via the
Google AI Studio free tier.

Rules this module must obey (from DECISION.md):

* The tool must run with NO API key. ``explain_with_llm`` returns the
  rule-based texts and a warning whenever there is no key, the network
  fails, the API errors, or the response does not parse.
* The LLM only ever receives a *structured summary* of the findings —
  never the raw trace file. The prompt builder takes ``AnalysisResult``
  objects (already-summarised findings + statistics), and the prompt is
  capped in size so a huge trace cannot leak in through a finding.
* No third-party dependency: the API is called with stdlib ``urllib``.
  Model: ``gemini-2.5-flash`` (free tier). Endpoint: Generative Language
  API ``generateContent``.
* The API key comes from the environment (``GEMINI_API_KEY`` or
  ``GOOGLE_API_KEY``) or ``--api-key``. It is never written to a file,
  log or report.

If Gemini answers, its texts *replace* the rule-based ones for the
findings it covers (``explanation_source`` becomes ``"gemini"``); findings
it does not cover keep their rule-based text. If anything goes wrong, the
caller gets the rule-based result plus a warning — the report is never
empty and the CLI never fails just because the LLM was unavailable.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

from .explain import explain_all
from .findings import AnalysisResult

MODEL = "gemini-2.5-flash"
API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:generateContent"
)
TIMEOUT_SECONDS = 30
# Hard cap on the prompt: findings summaries only, never raw trace text.
MAX_PROMPT_CHARS = 12_000

SYSTEM_INSTRUCTION = (
    "You are TraceSage, an expert in QNX 8.0 real-time operating systems, "
    "kernel tracing (tracelogger/traceprinter) and scheduling. You explain "
    "scheduling problems found in a QNX kernel trace to the engineer who "
    "must fix them. Be concrete and specific: name the threads, priorities "
    "and measured times from the findings, use QNX concepts correctly "
    "(priority-preemptive scheduling, FIFO/round-robin policies, priority "
    "inheritance with PTHREAD_PRIO_INHERIT, ISRs deferring work to threads, "
    "adaptive partitioning). Do not invent mutex ids, thread names, file "
    "names or numbers that are not in the findings. If a finding does not "
    "identify a mutex, say so instead of guessing one."
)


def get_api_key(explicit: str | None = None) -> str | None:
    """API key from an explicit flag, else the environment. None if absent."""
    if explicit:
        return explicit
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or None


def build_prompt(result: AnalysisResult) -> str:
    """Structured summary of findings -> prompt text (no raw trace data)."""
    lines = [
        SYSTEM_INSTRUCTION,
        "",
        "Findings from a QNX 8.0 kernel trace analysis "
        f"(source: {result.source_file or 'unknown'}, "
        f"{result.total_events} events, {result.cpu_count} CPU(s)):",
        "",
    ]
    for finding in result.sorted_findings():
        metrics = ", ".join(f"{k}={v}" for k, v in finding.metrics.items())
        lines.append(
            f"- [{finding.id}] type={finding.type} severity={finding.severity}\n"
            f"  title: {finding.title}\n"
            f"  summary: {finding.summary}\n"
            f"  metrics: {metrics or 'none'}\n"
            f"  evidence: {'; '.join(finding.evidence) or 'none'}"
        )
    lines.append("")
    lines.append(
        "For EACH finding, return a JSON array (and nothing else) with one "
        'object per finding: {"id": "<finding id>", "explanation": "<2-4 '
        'sentences: what caused this, in plain language, using the measured '
        'numbers>", "fix": ["<concrete fix step>", "<another step>", ...]}. '
        "Keep each fix list to 2-5 steps. Do not add findings, do not invent "
        "data, and keep the explanation grounded in the evidence given."
    )
    prompt = "\n".join(lines)
    if len(prompt) > MAX_PROMPT_CHARS:
        prompt = prompt[:MAX_PROMPT_CHARS] + "\n[truncated]"
    return prompt


def call_gemini(prompt: str, api_key: str) -> str:
    """One generateContent call. Returns the model's raw text. Raises on error."""
    body = json.dumps(
        {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.3, "maxOutputTokens": 4096},
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        f"{API_URL}?key={api_key}",
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        payload = json.loads(response.read().decode("utf-8"))
    try:
        return payload["candidates"][0]["content"]["parts"][0]["text"]
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError(f"unexpected Gemini response shape: {payload!r:.500}") from exc


def _strip_code_fences(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[: -len("```")]
    return text.strip()


def parse_gemini_response(text: str) -> dict:
    """Parse the model's JSON array into {finding_id: (explanation, fix)}.

    Raises ValueError on anything that is not a well-formed list of objects
    with an ``id`` — the caller then falls back to rule-based text.
    """
    data = json.loads(_strip_code_fences(text))
    if not isinstance(data, list):
        raise ValueError("Gemini response is not a JSON array")
    parsed = {}
    for item in data:
        if not isinstance(item, dict) or "id" not in item:
            raise ValueError("Gemini response item has no 'id'")
        explanation = str(item.get("explanation") or "").strip()
        fix = [str(step) for step in (item.get("fix") or []) if str(step).strip()]
        if not explanation:
            continue
        parsed[str(item["id"])] = (explanation, fix)
    return parsed


def explain_with_llm(
    result: AnalysisResult,
    api_key: str | None = None,
    *,
    _call=call_gemini,
) -> tuple[AnalysisResult, str, list]:
    """Explain all findings, preferring Gemini, falling back to rules.

    Returns ``(result, mode, warnings)`` where mode is ``"gemini"`` (at
    least one finding got a Gemini explanation), ``"rule-based"`` (offline
    fallback), and warnings lists what went wrong, if anything.

    ``_call`` is an injection point for tests (a fake Gemini function).
    """
    # Rule-based first, so every finding has text whatever happens next.
    explain_all(result)
    key = get_api_key(api_key)
    if not key:
        return result, "rule-based", [
            "No Gemini API key (set GEMINI_API_KEY) — using rule-based "
            "explanations. Everything else works identically offline."
        ]
    try:
        raw = _call(build_prompt(result), key)
        parsed = parse_gemini_response(raw)
    except (urllib.error.URLError, urllib.error.HTTPError, TimeoutError,
            ValueError, json.JSONDecodeError, OSError) as exc:
        return result, "rule-based", [
            f"Gemini request failed ({exc}) — using rule-based explanations."
        ]
    applied = 0
    for finding in result.findings:
        if finding.id in parsed:
            explanation, fix = parsed[finding.id]
            finding.explanation = explanation
            finding.fix = fix or finding.fix
            finding.explanation_source = "gemini"
            applied += 1
    if applied == 0:
        return result, "rule-based", [
            "Gemini answered but covered none of the findings — using "
            "rule-based explanations."
        ]
    warnings = []
    if applied < len(result.findings):
        warnings.append(
            f"Gemini explained {applied} of {len(result.findings)} findings; "
            "the rest use rule-based explanations."
        )
    return result, "gemini", warnings
