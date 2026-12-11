"""Tests for the analyzer detectors (build agent 1).

Uses the synthetic generator as fixtures: each scenario must produce
exactly the findings its name promises, and the healthy trace must
produce no problem findings.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.analyzer import analyze, analyze_trace  # noqa: E402
from tracesage.generator import generate  # noqa: E402
from tracesage.parser import parse_text  # noqa: E402


def analyze_scenario(scenario: str):
    return analyze(parse_text(generate(scenario)))


def by_type(result, finding_type):
    return [f for f in result.findings if f.type == finding_type]


class TestHealthy(unittest.TestCase):
    def test_no_problem_findings(self):
        result = analyze_scenario("healthy")
        problems = [f for f in result.findings if f.severity != "info"]
        self.assertEqual(problems, [])
        self.assertEqual(result.worst_severity(), "info")

    def test_stats_present(self):
        result = analyze_scenario("healthy")
        self.assertGreater(result.total_events, 50)
        self.assertEqual(result.trace_origin, "synthetic")
        self.assertEqual(result.cycles_per_sec, 1_000_000_000)
        self.assertIn("ready_latency_us", result.stats)
        self.assertLess(result.stats["ready_latency_us"]["max"], 5000)


class TestPriorityInversion(unittest.TestCase):
    def test_inversion_found_with_victim_and_blocker(self):
        result = analyze_scenario("priority-inversion")
        inversions = by_type(result, "priority-inversion")
        self.assertEqual(len(inversions), 2)  # 200 ms + 5 ms waits
        big = max(inversions, key=lambda f: f.metrics["ready_wait_us"])
        self.assertEqual(big.severity, "critical")
        self.assertEqual(big.thread["pid"], 200)
        self.assertEqual(big.thread["tid"], 1)
        self.assertEqual(big.metrics["high_priority"], 50)
        self.assertEqual(big.metrics["low_pid"], 200)
        self.assertEqual(big.metrics["low_tid"], 2)  # mid thread ran longest
        self.assertEqual(big.metrics["low_priority"], 20)
        # ~200 ms wait (200_000 us + small scheduling gaps).
        self.assertGreaterEqual(big.metrics["ready_wait_us"], 200_000)
        self.assertLess(big.metrics["ready_wait_us"], 210_000)
        # No invented mutex id (QA Q2).
        self.assertNotIn("mutex", big.metrics)
        self.assertTrue(any("mutex" in line.lower() and "not identified" in line
                            for line in big.evidence))

    def test_inversion_finding_ids(self):
        result = analyze_scenario("priority-inversion")
        ids = [f.id for f in by_type(result, "priority-inversion")]
        self.assertEqual(ids, ["PI-001", "PI-002"])


class TestDeadlineMiss(unittest.TestCase):
    def test_ready_latency_finding(self):
        result = analyze_scenario("deadline-miss")
        # No inversion here: the waiter is delayed by HIGHER-priority
        # work, so the inversion detector must stay silent.
        self.assertEqual(by_type(result, "priority-inversion"), [])
        latencies = by_type(result, "ready-latency")
        self.assertEqual(len(latencies), 1)  # one per thread
        finding = latencies[0]
        self.assertEqual(finding.thread["tid"], 1)
        self.assertEqual(finding.metrics["threshold_us"], 5000)
        self.assertGreaterEqual(finding.metrics["max_us"], 12_000)
        self.assertLess(finding.metrics["max_us"], 13_000)
        self.assertEqual(finding.metrics["count"], 6)

    def test_interrupt_latency_finding(self):
        result = analyze_scenario("deadline-miss")
        interrupts = by_type(result, "interrupt-latency")
        self.assertEqual(len(interrupts), 1)
        finding = interrupts[0]
        self.assertEqual(finding.metrics["interrupt_number"], "7")
        self.assertGreaterEqual(finding.metrics["duration_us"], 800)
        self.assertLess(finding.metrics["duration_us"], 900)
        self.assertEqual(finding.metrics["count"], 4)


class TestThreadChurn(unittest.TestCase):
    def test_churn_found(self):
        result = analyze_scenario("thread-churn")
        churn = by_type(result, "thread-churn")
        self.assertEqual(len(churn), 1)
        finding = churn[0]
        self.assertEqual(finding.thread, {"pid": 400})
        self.assertEqual(finding.metrics["count"], 30)
        self.assertGreater(finding.metrics["rate_per_s"], 10)


class TestCpuUsage(unittest.TestCase):
    def test_hog_thread_reported_as_info(self):
        result = analyze_scenario("priority-inversion")
        usage = by_type(result, "cpu-usage")
        self.assertEqual(len(usage), 1)
        self.assertEqual(usage[0].severity, "info")
        self.assertGreater(usage[0].metrics["cpu_percent"], 50)


class TestEdgeCases(unittest.TestCase):
    def test_no_priority_warns_and_skips_inversion(self):
        text = (
            "TRACEPRINTER version 1.02\n"
            "-- HEADER FILE INFORMATION --\n"
            "TRACE_CYCLES_PER_SEC: 1000000000\n"
            "TRACE_CPU_NUM: 1\n"
            "-- KERNEL EVENTS --\n"
            "t:0x00001000 CPU:00 THREAD :THREADY pid:1 tid:1\n"
            "t:0x00002000 CPU:00 THREAD :THRUNNING pid:1 tid:1\n"
        )
        result = analyze(parse_text(text))
        self.assertEqual(by_type(result, "priority-inversion"), [])
        self.assertTrue(any("tracelogger -w" in w for w in result.warnings))

    def test_empty_trace_raises(self):
        with self.assertRaises(ValueError) as ctx:
            analyze(parse_text(""))
        self.assertIn("analyzer", str(ctx.exception))

    def test_missing_time_base_raises(self):
        text = (
            "TRACEPRINTER version 1.02\n-- KERNEL EVENTS --\n"
            "t:0x00001000 CPU:00 THREAD :THRUNNING pid:1 tid:1\n"
        )
        with self.assertRaises(ValueError):
            analyze(parse_text(text))

    def test_analyze_trace_sets_source_and_origin(self):
        import tempfile
        with tempfile.NamedTemporaryFile(
                "w", suffix=".txt", delete=False) as handle:
            handle.write(generate("healthy"))
            path = handle.name
        result = analyze_trace(path)
        self.assertEqual(result.source_file, path)
        self.assertEqual(result.trace_origin, "synthetic")

    def test_json_round_trip(self):
        import json
        from tracesage.findings import AnalysisResult
        result = analyze_scenario("deadline-miss")
        restored = AnalysisResult.from_json(result.to_json())
        self.assertEqual(len(restored.findings), len(result.findings))
        self.assertEqual(restored.findings[0].id, result.findings[0].id)


if __name__ == "__main__":
    unittest.main()
