"""Tests for the self-contained HTML report."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.explain import explain_all  # noqa: E402
from tracesage.findings import AnalysisResult, Finding  # noqa: E402
from tracesage.report import render_html  # noqa: E402


class TestReport(unittest.TestCase):
    def _result(self):
        result = AnalysisResult(
            source_file="run.txt", total_events=100, cpu_count=1,
            findings=[
                Finding(id="PI-001", type="priority-inversion", severity="high",
                        title="Priority inversion", summary="blocked 1840 us",
                        metrics={"ready_wait_us": 1840}, evidence=["e1"]),
                Finding(id="CU-001", type="cpu-usage", severity="info",
                        title="CPU share", summary="61% of CPU",
                        metrics={"cpu_percent": 61.2}),
            ])
        return explain_all(result)

    def test_contains_findings_and_explanations(self):
        html_doc = render_html(self._result(), llm_mode="rule-based")
        self.assertIn("PI-001", html_doc)
        self.assertIn("Priority inversion", html_doc)
        self.assertIn("PTHREAD_PRIO_INHERIT", html_doc)
        self.assertIn("rule-based", html_doc)

    def test_worst_first_ordering(self):
        html_doc = render_html(self._result())
        self.assertLess(html_doc.index("PI-001"), html_doc.index("CU-001"))

    def test_self_contained_no_external_resources(self):
        html_doc = render_html(self._result())
        self.assertNotIn("<script", html_doc)
        self.assertNotIn("http://", html_doc)
        self.assertNotIn("https://", html_doc)
        self.assertNotIn("@import", html_doc)

    def test_escaping(self):
        result = AnalysisResult(findings=[Finding(
            id="X", type="cpu-usage", severity="info",
            title="<script>alert(1)</script>", summary="<b>bold</b>")])
        html_doc = render_html(explain_all(result))
        self.assertNotIn("<script>alert(1)</script>", html_doc)
        self.assertIn("&lt;script&gt;", html_doc)

    def test_empty_result_says_clean(self):
        html_doc = render_html(AnalysisResult(source_file="healthy.txt"))
        self.assertIn("No scheduling problems found", html_doc)


if __name__ == "__main__":
    unittest.main()
