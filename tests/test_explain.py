"""Tests for the rule-based explainer (offline fallback)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.explain import explain_all, explain_finding  # noqa: E402
from tracesage.findings import AnalysisResult, Finding  # noqa: E402


def make_finding(type_, **kwargs):
    base = dict(id="T-001", type=type_, severity="high",
                title="test", summary="test summary")
    base.update(kwargs)
    return Finding(**base)


class TestExplain(unittest.TestCase):
    def test_priority_inversion_uses_numbers_and_no_mutex_invented(self):
        f = explain_finding(make_finding(
            "priority-inversion",
            metrics={"ready_wait_us": 1840, "high_priority": 20, "low_priority": 10},
            evidence=["low thread entered THMUTEX"],
            thread={"pid": 3, "tid": 2, "priority": 20}))
        self.assertIn("1,840", f.explanation)
        self.assertIn("PTHREAD_PRIO_INHERIT", " ".join(f.fix))
        self.assertIn("does not identify", f.explanation)
        self.assertEqual(f.explanation_source, "rule-based")
        self.assertGreaterEqual(len(f.fix), 2)

    def test_priority_inversion_with_known_mutex_names_it(self):
        f = explain_finding(make_finding(
            "priority-inversion",
            metrics={"ready_wait_us": 2400, "mutex": "sensor_buf_mutex"},
            thread={"pid": 5, "tid": 1}))
        self.assertIn("sensor_buf_mutex", f.explanation)
        self.assertNotIn("does not identify", f.explanation)

    def test_ready_latency_quotes_p95_and_ratio(self):
        f = explain_finding(make_finding(
            "ready-latency",
            metrics={"p95_us": 240, "max_us": 1840, "threshold_us": 500},
            thread={"pid": 3, "tid": 2}))
        self.assertIn("240", f.explanation)
        self.assertIn("3.7x", f.explanation)  # 1840/500
        self.assertTrue(f.fix)

    def test_interrupt_latency_and_churn(self):
        f = explain_finding(make_finding(
            "interrupt-latency",
            metrics={"duration_us": 640, "interrupt_number": 7}))
        self.assertIn("640", f.explanation)
        self.assertIn("InterruptWait", " ".join(f.fix))
        g = explain_finding(make_finding(
            "thread-churn", metrics={"count": 480, "rate_per_s": 48.0}))
        self.assertIn("480", g.explanation)
        self.assertIn("thread pool", " ".join(g.fix).lower())

    def test_unknown_type_gets_generic_text_not_crash(self):
        f = explain_finding(make_finding("something-new"))
        self.assertIn("test summary", f.explanation)
        self.assertTrue(f.fix)

    def test_explain_all_covers_every_finding(self):
        result = AnalysisResult(findings=[
            make_finding("priority-inversion", id="A"),
            make_finding("ready-latency", id="B"),
        ])
        explain_all(result)
        self.assertTrue(all(f.explanation for f in result.findings))


if __name__ == "__main__":
    unittest.main()
