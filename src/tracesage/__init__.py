"""TraceSage for QNX — host-side analyzer for QNX 8.0 kernel traces.

Package layout (build agent 1 owns parser + analyzer, build agent 2 owns
the rest — see INTERFACE.md in the team folder):

    tracesage.findings   shared Finding / AnalysisResult dataclasses (the
                         contract between the analyzer and the LLM/report/CLI
                         layers — agent 1's analyzer returns AnalysisResult)
    tracesage.parser     (agent 1) traceprinter text parser
    tracesage.analyzer  (agent 1) detectors: priority inversion, READY->RUNNING
                         latency, interrupt latency, thread churn, CPU usage
    tracesage.generate   (agent 1) synthetic trace generator
    tracesage.explain    (agent 2) rule-based explanations (offline fallback)
    tracesage.llm        (agent 2) Gemini API layer (optional, free tier)
    tracesage.report     (agent 2) self-contained HTML report
    tracesage.cli        (agent 2) command-line interface

No third-party dependencies: offline mode uses only the standard library.
The Gemini layer also uses only urllib, so `pip install` is not required.
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
