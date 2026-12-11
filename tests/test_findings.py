"""Tests for the findings data model (build agent 2's contract)."""

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from tracesage.findings import AnalysisResult, Finding  # noqa: E402


class TestFindingRoundTrip(unittest.TestCase):
    def test_json_round_trip(self):
        finding = Finding(
            id="PI-001", type="priority-inversion", severity="high",
            title="t", summary="s",
            thread={"pid": 3, "tid": 2, "priority": 20},
            metrics={"ready_wait_us": 1840},
            evidence=["a", "b"],
        )
        restored = Finding.from_dict(json.loads(json.dumps(finding.to_dict())))
        self.assertEqual(restored, finding)

    def test_result_round_trip_and_sorting(self):
        result = AnalysisResult(
            source_file="x.txt", total_events=10,
            findings=[
                Finding(id="B", type="cpu-usage", severity="info", title="", summary=""),
                Finding(id="A", type="priority-inversion", severity="critical", title="", summary=""),
                Finding(id="C", type="ready-latency", severity="medium", title="", summary=""),
            ],
        )
        restored = AnalysisResult.from_json(result.to_json())
        self.assertEqual([f.id for f in restored.sorted_findings()], ["A", "C", "B"])
        self.assertEqual(restored.worst_severity(), "critical")
        self.assertEqual(restored.severity_counts()["critical"], 1)

    def test_bare_list_json_accepted(self):
        result = AnalysisResult.from_json(
            '[{"id": "X", "type": "cpu-usage", "severity": "info", "title": "", "summary": ""}]')
        self.assertEqual(len(result.findings), 1)

    def test_fixture_files_parse(self):
        examples = Path(__file__).resolve().parent.parent / "examples"
        for name in ("findings-priority-inversion.json",
                     "findings-healthy.json", "findings-mixed.json"):
            result = AnalysisResult.from_json((examples / name).read_text())
            self.assertEqual(result.trace_origin, "synthetic", name)
        mixed = AnalysisResult.from_json(
            (examples / "findings-mixed.json").read_text())
        self.assertEqual(len(mixed.findings), 4)
        self.assertEqual(mixed.worst_severity(), "critical")


if __name__ == "__main__":
    unittest.main()
